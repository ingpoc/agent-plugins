#!/usr/bin/env python3
"""Release ACU from one frozen commit; --check is the source-only CI gate.

After external sign/notarize, prepare the downloadable manifest, installer and
checksums with scripts/release_assets.py build --dmg PATH --out DIR. Its upload
subcommand is dry-run by default; publication is a separate authorized step."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = 'plugins/agent-computer-use'
APP = Path('/Applications/Agent Computer Use.app')


def output(command, *, root=ROOT):
    return subprocess.check_output(command, cwd=root, text=True).strip()


def policy(root=ROOT, *, base=None):
    """Shared by CI, pre-commit, and release; no GUI or installed-state access."""
    package = root / PACKAGE
    version = json.loads((package / 'plugin.json').read_text())['version']
    cursor = json.loads((package / '.cursor-plugin/plugin.json').read_text())['version']
    claude_path = package / '.claude-plugin/plugin.json'
    claude = json.loads(claude_path.read_text())['version'] if claude_path.is_file() else version
    app = plistlib.loads((package / 'skills/macos-cua/service/Resources/Info.plist').read_bytes())
    grok_path = package / '.grok-plugin/plugin.json'
    grok = json.loads(grok_path.read_text())['version'] if grok_path.is_file() else version
    if cursor != version or claude != version or grok != version or app['CFBundleShortVersionString'] != version or app.get('CFBundleVersion') != version:
        raise RuntimeError('release metadata versions disagree with plugin.json')
    baseline = base or os.environ.get('AGENT_PLUGINS_RELEASE_BASE') or (
        'refs/remotes/origin/main' if os.environ.get('CI') else 'HEAD')
    base = output(['git','rev-parse','--verify',baseline+'^{commit}'],root=root)
    changed = output(['git','diff','--name-only',base,'--',PACKAGE],root=root).splitlines()
    shipped = [p for p in changed if not {'tests','Tests'} & set(Path(p).parts)]
    if shipped:
        previous = subprocess.run(['git','show',f'{base}:{PACKAGE}/plugin.json'],
                                  cwd=root,text=True,capture_output=True)
        if previous.returncode == 0:
            old = json.loads(previous.stdout)['version']
            def semver(value):
                if not re.fullmatch(r'\d+\.\d+\.\d+',value):
                    raise RuntimeError('release versions must use stable major.minor.patch')
                return tuple(map(int,value.split('.')))
            if semver(version) <= semver(old):
                raise RuntimeError('shipped package changes require a version increase')
    return {'version': version, 'base':base}


def frozen(root, head):
    if output(['git', 'rev-parse', 'HEAD'], root=root) != head:
        raise RuntimeError('HEAD changed during release')
    if output(['git', 'status', '--porcelain', '--untracked-files=all'], root=root):
        raise RuntimeError('release requires a clean committed worktree')


def contract_module(root):
    path = root / PACKAGE / 'skills/macos-cua/scripts/runtime_contract.py'
    spec = importlib.util.spec_from_file_location('acu_release_contract', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def mcp(plugin, *, compute=False):
    messages = [
        {'jsonrpc':'2.0', 'id':1, 'method':'initialize', 'params':{
            'protocolVersion':'2025-11-25', 'capabilities':{},
            'clientInfo':{'name':'release-gate','version':'1'}}},
        {'jsonrpc':'2.0', 'method':'notifications/initialized'},
        {'jsonrpc':'2.0', 'id':2, 'method':'tools/list', 'params':{}},
    ]
    if compute:
        for identifier, digit in [(3,'7'), (4,'9')]:
            messages.append({'jsonrpc':'2.0', 'id':identifier, 'method':'tools/call', 'params':{
                'name':'act', 'arguments':{'app':'Calculator', 'steps':[
                    {'op':'click','label':label} for label in ['All Clear',digit,'Multiply','8','Equals']],
                    'expect':{'value':{'label':'Edit field','equals':str(int(digit)*8)}}}}})
    messages.append({'jsonrpc':'2.0','id':5,'method':'tools/call','params':{
        'name':'state','arguments':{'app':'Calculator','max':35}}})
    result = subprocess.run([str(plugin/'bin/agent-computer-use-mcp')],
        input=''.join(json.dumps(row)+'\n' for row in messages), text=True,
        capture_output=True, timeout=60)
    if result.returncode:
        raise RuntimeError('installed MCP startup failed: ' + result.stderr.strip())
    rows = {r['id']:r for line in result.stdout.splitlines()
            if (r := json.loads(line)).get('id') is not None}
    version = rows[1]['result']['serverInfo']['version']
    if {t['name'] for t in rows[2]['result']['tools']} != {'state','act','sessions','voice_control'}:
        raise RuntimeError('installed MCP tool contract differs')
    def data(identifier):
        result = rows[identifier]['result']
        value = result.get('structuredContent') or json.loads(result['content'][0]['text'])
        if not value.get('ok') or result.get('isError'):
            raise RuntimeError('installed MCP returned an unsuccessful result')
        return value
    if compute and not all(data(i).get('verified') is True for i in (3,4)):
        raise RuntimeError('Calculator actions were not verified')
    state = data(5)['text']
    if compute and 'value="72"' not in state:
        raise RuntimeError('independent Calculator readback is not 72')
    return version, state


def service_probe(root=ROOT):
    service = root / PACKAGE / 'skills/macos-cua/service'
    service_path = str(service)
    if service_path not in sys.path:
        sys.path.insert(0, service_path)
    from cua_client import CUAClient

    client = CUAClient()
    def probe(timeout):
        started = time.monotonic()
        try:
            client._sock = client._probe(timeout=timeout)
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError('runtime_contract probe deadline expired')
            client._sock.settimeout(remaining)
            client.call('runtime_contract', retry=False)
        finally:
            client.close()
    return client.socket_path, probe


def wait_for_service_probe(probe, socket_path, *, timeout=30.0, poll_interval=0.2):
    deadline = time.monotonic() + timeout
    last_error = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            probe(remaining)
            if time.monotonic() <= deadline:
                return
            last_error = TimeoutError('service probe exceeded its deadline')
            break
        except OSError as exc:
            last_error = exc
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval, remaining))
    raise RuntimeError(f'CUAService did not answer probe at {socket_path} within {timeout:g}s: {last_error}')


def restart_app(app, *, probe, socket_path, timeout=30.0, poll_interval=0.2):
    candidates = subprocess.run(['pgrep','-x','CUAService'], text=True, capture_output=True).stdout.split()
    for candidate in candidates:
        command = output(['ps','-o','comm=','-p',candidate])
        if command != str(app/'Contents/MacOS/CUAService'):
            continue
        pid = int(candidate)
        os.kill(pid, signal.SIGTERM)
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(.1)
        else:
            raise RuntimeError('previous service failed to stop')
    subprocess.run(['open',str(app)], check=True)
    wait_for_service_probe(probe, socket_path, timeout=timeout, poll_interval=poll_interval)


def voice_events(rows):
    """Require an ordered same-session input/action/response chain; keep no transcript."""
    sessions = {}
    for row in rows:
        sid = row.get('session_id')
        if not sid:
            continue
        state = sessions.setdefault(sid, {'input':False,'action':False,'done':False,'failed':False})
        kind = row.get('kind')
        if kind in {'realtime_error','ws_closed','tool_error','reconnecting'}:
            state['failed'] = True
        if kind == 'user_transcript':
            state['input'] = True
        if kind == 'tool_result' and row.get('tool') == 'cua_act' and row.get('app') == 'Calculator' and row.get('ok') is True:
            state['action'] = state['input']
        if kind in {'startup', 'session_phase'} and row.get('phase') == 'response_done' and row.get('status') == 'ok':
            state['done'] = state['action']
    return next((sid for sid,s in sessions.items()
                 if s['input'] and s['action'] and s['done'] and not s['failed']), None)


def voice_smoke(plugin, version):
    activity = Path.home()/'.cache/macos-cua/samantha-activity.jsonl'
    offset = activity.stat().st_size if activity.exists() else 0
    print('VOICE SMOKE: turn Samantha ON and say: Open Calculator and calculate thirteen times seventeen. Expected: 221. The window is 90 seconds.', flush=True)
    deadline = time.monotonic()+90
    while time.monotonic() < deadline:
        rows = []
        if activity.exists():
            if activity.stat().st_size < offset:
                raise RuntimeError('voice activity log rotated during proof')
            with activity.open('rb') as stream:
                stream.seek(offset)
                for line in stream:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
        sid = voice_events(rows)
        if sid:
            _, state = mcp(plugin)
            if 'value="221"' not in state or 'value="13 × 17"' not in state:
                raise RuntimeError('voice tool completed but independent display is not 13 × 17 = 221')
            listeners = output(['lsof','-nP','-a','-c','voice-cua','-iTCP','-sTCP:LISTEN','-Fn'])
            matches = []
            for line in listeners.splitlines():
                if not line.startswith('n127.0.0.1:'):
                    continue
                port = int(line.rsplit(':',1)[1])
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/health',timeout=3) as response:
                    health = json.load(response)
                if health.get('service') == 'voice-cua' and health.get('version') == version:
                    with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/session/status',timeout=3) as response:
                        status = json.load(response)
                    if all(status.get(k) is True for k in ('active','ready','audio')) and status.get('text_only') is False:
                        matches.append(port)
            if len(matches) != 1:
                raise RuntimeError('could not establish one matching live audio gateway')
            return {'session_id':sid,'port':matches[0],'calculator':'13 × 17 = 221','audio':True}
        time.sleep(.5)
    raise RuntimeError('fresh spoken input, successful action and completed response were not proven')


HYGIENE_GATES = ('worktree-placement','duplicate-clones','local-only-work')


def owning_clone_root(worktree):
    worktree = Path(worktree).resolve()
    common_dir = Path(output(['git','rev-parse','--git-common-dir'],root=worktree))
    return (common_dir if common_dir.is_absolute() else worktree/common_dir).resolve().parent


def hygiene_failures(report_rows, root=ROOT):
    """FAIL items from clone checks and placement checks for this release worktree."""
    worktree = Path(root).resolve()
    clone = owning_clone_root(worktree)
    found = []
    for row in report_rows:
        if row.get('check') not in HYGIENE_GATES or row.get('status') != 'FAIL':
            continue
        items = row.get('items', [])
        if row['check'] == 'local-only-work' and isinstance(row.get('failure_items'), list):
            items = row['failure_items']
        for item in items:
            text = item if isinstance(item,str) else json.dumps(item)
            if row['check'] == 'local-only-work' and not isinstance(row.get('failure_items'), list):
                # Older installed hygiene versions mix non-failing notes into
                # the global FAIL row. Preserve actual errors, ignore only
                # these exact informational notes.
                if re.search(r': (?:approved local-only record is stale|\d+ dirty file\(s\) remain in place(?:; bundle covers committed refs only)?)$', text):
                    continue
            if row['check'] == 'duplicate-clones':
                _, separator, clones = text.partition(' -> ')
                matches = separator and f", {clone}, " in f", {clones}, "
            elif row['check'] == 'local-only-work':
                path = text.split(':',1)[0].strip()
                matches = Path(path).expanduser().resolve() == clone
            else:
                matches = Path(text.strip()).expanduser().resolve() == worktree
            if matches:
                found.append(f"{row['check']}: {text[:200]}")
    return found


def hygiene_gate(override, report=None):
    """Fail fast on machine hygiene before building; docs/dev-lifecycle.md, Enforcement."""
    tool = Path(os.environ.get('AGENT_PLUGINS_HYGIENE') or Path.home()/'.agents/bin/hygiene.py')
    if not tool.is_file():
        return {'checked':False,'reason':f'{tool} missing','override':override}
    proc = subprocess.run([sys.executable,str(tool),'check','--json'],capture_output=True,text=True,timeout=300)
    try:
        rows = json.loads(proc.stdout)
    except ValueError as exc:
        raise RuntimeError(f'hygiene check returned no JSON ({proc.returncode})') from exc
    failures = hygiene_failures(rows)
    result = {'checked':True,'failures':failures,'override':override}
    if report is not None:
        report['hygiene'] = result
    if failures and not override:
        raise RuntimeError('hygiene check fails for agent-plugins; clean up first '
                           '(or pass --hygiene-override and say why):\n  ' + '\n  '.join(failures))
    return result


@contextmanager
def exclusive_release(path):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('a') as stream:
        try:
            fcntl.flock(stream,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('another ACU release is active') from exc
        try:
            yield
        finally:
            fcntl.flock(stream,fcntl.LOCK_UN)


def release(args, root=ROOT):
    report_path = args.report.expanduser().resolve()
    if report_path.is_relative_to(root.resolve()):
        raise RuntimeError('release evidence must be outside the source worktree')
    report_path.parent.mkdir(parents=True,exist_ok=True)
    report = {'ok':False,'release_ready':False,'steps':[], 'voice_left_on':'unknown'}
    def save():
        temporary = report_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(report,indent=2)+'\n')
        temporary.replace(report_path)
    try:
        head = output(['git','rev-parse','HEAD'],root=root)
        report['commit'] = head
        report['dirty_paths'] = output(['git','status','--porcelain','--untracked-files=all'],root=root).splitlines()
        frozen(root,head)
        report.update({'commit':head,'branch':output(['git','branch','--show-current'],root=root),
                       'worktrees':output(['git','worktree','list','--porcelain'],root=root), **policy(root,base=os.environ.get('AGENT_PLUGINS_RELEASE_BASE') or 'refs/remotes/origin/main')})
        report['hygiene'] = hygiene_gate(getattr(args,'hygiene_override',False),report)
        save()
        module = contract_module(root)
        identity = module.package_identity(root/PACKAGE)
        report['identity'] = identity
        microphone = APP/'Contents/Helpers/voice-cua.app/Contents/MacOS/voice-cua'
        if microphone.is_file():
            try:
                probe = subprocess.run([str(microphone),'--preflight-mic'],capture_output=True,text=True,timeout=30)
                report['microphone_preflight'] = {'ok':probe.returncode == 0, 'exit_code':probe.returncode,
                    'detail':(probe.stderr or probe.stdout).strip()[:300], 'source':'existing installed app'}
            except (OSError, subprocess.TimeoutExpired) as exc:
                report['microphone_preflight'] = {'ok':False,'detail':str(exc)[:300], 'source':'existing installed app'}
        else:
            report['microphone_preflight'] = {'ok':None,'detail':'No installed helper available for preflight'}
        save()
        def run(name, command, timeout=1800):
            frozen(root,head)
            log = report_path.parent/(report_path.stem+'-'+name+'.log')
            step = {'name':name,'ok':False,'log':str(log)}
            report['steps'].append(step);save()
            started = time.monotonic()
            env = {**os.environ, 'ACU_ISLAND_ACTIVITY':'0'} if name.startswith('live-') else None
            with log.open('w') as stream:
                result = subprocess.run(command,cwd=root,stdout=stream,stderr=subprocess.STDOUT,timeout=timeout,env=env)
            step.update({'exit_code':result.returncode,'seconds':round(time.monotonic()-started,3)})
            if result.returncode:
                raise RuntimeError(f'{name} failed; see {log}')
            frozen(root,head)
            step['ok'] = True;save()
        run('source-checks',[sys.executable,'scripts/check.py'])
        if not args.verify_installed:
            command = [sys.executable,str(root/PACKAGE/'skills/macos-cua/service/install_service.py'),'--release']
            if args.sign_only:
                command.append('--sign-only')
            run('build-install',command)
            destination = Path.home()/'.agents/plugins/agent-computer-use'
            if destination.resolve() == (root/PACKAGE).resolve() or destination.is_symlink():
                raise RuntimeError('installed source must be a separate ordinary directory')
            destination.mkdir(parents=True,exist_ok=True)
            run('sync-installed',['rsync','-a','--delete','--exclude=.DS_Store','--exclude=.build',
                '--exclude=__pycache__','--exclude=run/',str(root/PACKAGE)+'/',str(destination)+'/'])
            socket_path, probe = service_probe(root)
            restart_app(APP, probe=probe, socket_path=socket_path)
        refreshed = json.loads(output(['codex','plugin','add','agent-computer-use@personal','--json'],root=root))
        plugin = Path(refreshed['installedPath'])
        if module.package_identity(plugin) != identity:
            raise RuntimeError('installed Codex package does not match source')
        report['installed_plugin'] = str(plugin)
        run('signature',['codesign','--verify','--deep','--strict',str(APP)],60)
        if not args.sign_only:
            run('notarization',['xcrun','stapler','validate',str(APP)],60)
        report['notarization'] = 'not_verified_signed_only' if args.sign_only else 'staple_verified'
        report['stage'] = 'runtime-contract'
        save()
        module.check(root/PACKAGE, APP)
        report.pop('stage', None)
        for name, relative in [('client','service/Tests/CUAServiceTests/integration_cua_client.py'),
                ('cursor','tests/integration_macos_cua_cursor.py'),('fd','tests/integration_service_fd_hygiene.py')]:
            run('live-'+name,[sys.executable,'scripts/run_strict.py','--allowlist','scripts/check_test_allowlist.json',
                '-q','module',str(root/PACKAGE/'skills/macos-cua'/relative)],120)
        version, _ = mcp(plugin,compute=True)
        if version != identity['version']:
            raise RuntimeError('fresh MCP process version does not match candidate')
        report['native_smoke'] = {'ok':True,'fresh_mcp':True,'version':version,'independent_readback':True}
        report['existing_client'] = 'not_checked'
        run('microphone',[str(APP/'Contents/Helpers/voice-cua.app/Contents/MacOS/voice-cua'),'--preflight-mic'],30)
        if getattr(args, 'skip_voice_smoke', False):
            report['stage'] = 'voice-smoke'
            report['voice'] = {'ok': False, 'reason': 'not exercised; spoken acceptance pending'}
            save()
            print('Installed checks passed; spoken acceptance remains pending.', flush=True)
            return 1
        report['stage'] = 'voice-smoke'
        save()
        report['voice'] = voice_smoke(plugin,version)
        report.pop('stage', None)
        report['voice_left_on'] = True
        frozen(root,head)
        if module.package_identity(root/PACKAGE) != identity:
            raise RuntimeError('package changed during release')
        report.update({'ok':True,'release_ready':not args.sign_only,'local_ready':True})
        return 0
    except Exception as exc:
        report['error'] = str(exc)
        if isinstance(exc, OSError) and exc.filename:
            report['error_path'] = str(exc.filename)
        print(str(exc),file=sys.stderr)
        return 1
    finally:
        save()
        print(f'Evidence: {report_path}',flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true',help='Source policy only; safe in CI.')
    parser.add_argument('--verify-installed',action='store_true',help='Reuse the existing app; refresh and verify the Codex package without rebuilding or restarting.')
    parser.add_argument('--skip-voice-smoke',action='store_true',help='Stop after installed checks without requesting speech; release remains not ready.')
    parser.add_argument('--sign-only',action='store_true',help='Local signed validation; never produces distribution-ready evidence.')
    parser.add_argument('--hygiene-override',action='store_true',help='Release despite hygiene FAILs for agent-plugins; recorded in the report.')
    parser.add_argument('--report',type=Path,default=Path.home()/'.agents/artifacts/acu-release.json')
    parser.add_argument('--plugin', choices=['agent-computer-use', 'developer-observability', 'batched-change-list'], default='agent-computer-use')
    parser.add_argument('--pr', type=int, help='Open Origin PR containing the exact candidate head')
    args = parser.parse_args(argv)
    if args.plugin in ('developer-observability', 'batched-change-list'):
        if not args.pr or args.check or args.verify_installed or args.skip_voice_smoke or args.sign_only or args.hygiene_override:
            parser.error(f'{args.plugin} requires --pr and does not accept ACU release options')
        if args.plugin == 'developer-observability':
            from release_developer_observability import release_observability as release_plugin
        else:
            from release_batched_change_list import release_batched_change_list as release_plugin
        try:
            with exclusive_release(Path.home()/'.cache/macos-cua/release.lock'):
                return release_plugin(ROOT, args.pr)
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    if args.check:
        try:
            print(json.dumps(policy()));return 0
        except Exception as exc:
            print(str(exc),file=sys.stderr);return 1
    try:
        with exclusive_release(Path.home()/'.cache/macos-cua/release.lock'):
            return release(args)
    except (RuntimeError, OSError) as exc:
        print(str(exc),file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
