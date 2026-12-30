"""Exact, privacy-bounded Origin check receipts. No command or log reads here."""
from __future__ import annotations

import hashlib
import json
import re
from .scrub import scrub

UNKNOWN = 'unknown'
MAX_ATTEMPT_BYTES = 512
_HEAD = re.compile(r'[0-9a-fA-F]{40}')
_TOKEN = re.compile(r'[A-Za-z0-9_.:-]{1,512}')
# Only relative repository paths rooted in the check runner's known folders.
_PATH = re.compile(r'(?:^|/)((?:plugins|scripts)/[A-Za-z0-9_.+/-]+):([1-9][0-9]{0,7}): error:')
_SCALAR = r'-?[0-9]{1,12}|true|false|nil'
_OPERAND = rf'(?:Optional\((?:{_SCALAR})\)|(?:{_SCALAR}))'
_EQUAL = re.compile(rf'^XCTAssertEqual failed: \("({_OPERAND})"\) is not equal to \("({_OPERAND})"\)(?: - (.*))?$')
_RPC_CODE = re.compile(r'\berror: Optional\(CUAService\.RPCError\(code: (-?[0-9]{1,12}), message: ')
_ACU_HIT_TEST = 'CUAServiceTests.CursorOverlayVisibilityTests.testMethodRouterRefusesForcedHitTestMiss'
_ACU_HIT_FILE = 'plugins/agent-computer-use/skills/macos-cua/service/Tests/CUAServiceTests/CursorOverlayTests.swift'
_ACU_PHASE = 'swift plugins/agent-computer-use/skills/macos-cua/service'
_TRUTH = re.compile(r'^XCTAssert(True|False) failed\b')


def digest(parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()


def _public_attempt(attempt, head):
    # Origin emits ci-<12 SHA digits>-<13 digit timestamp>. Its head
    # prefix must match the separately validated head; arbitrary tokens
    # never get this exception to generic scrub.
    return (scrub(attempt, MAX_ATTEMPT_BYTES) == attempt or
            re.fullmatch(r'ci-' + re.escape(head[:12].lower()) + r'-[0-9]{13}', attempt) is not None)


def identity(summary, project, source):
    if not isinstance(summary, dict):
        return None
    pr, head, attempt = (summary.get(key) for key in ('pr', 'head', 'attempt'))
    if (type(pr) is not int or not 0 < pr <= 2**53 - 1 or
            not isinstance(head, str) or not _HEAD.fullmatch(head) or
            not isinstance(attempt, str) or not _TOKEN.fullmatch(attempt) or
            len(attempt.encode()) > MAX_ATTEMPT_BYTES or
            not all(isinstance(x, str) and x and scrub(x, 256) == x for x in (project, source))):
        return None
    # Commit to the full attempt (including any opaque/secret-like token)
    # without publishing that token. Only scrub-preserved labels are exposed.
    return {'project': project, 'source': source, 'pr': pr, 'head': head.lower(),
            'attempt_hash': digest(['origin-ci-attempt/v1', attempt]),
            'legacy_ref': (attempt.lower() if re.fullmatch(r'[0-9a-fA-F]{24}', attempt) else
                           hashlib.sha256(attempt.encode()).hexdigest()[:24]),
            'attempt': attempt if _public_attempt(attempt, head) else UNKNOWN}


def identity_key(value):
    if not isinstance(value, dict):
        return None
    project, source, pr, head, attempt_hash = (value.get(x) for x in
                                               ('project', 'source', 'pr', 'head', 'attempt_hash'))
    if (not all(isinstance(x, str) and x and scrub(x, 256) == x for x in (project, source)) or
            type(pr) is not int or not 0 < pr <= 2**53 - 1 or not isinstance(head, str) or
            not re.fullmatch(r'[0-9a-f]{40}', head) or not isinstance(attempt_hash, str) or
            not re.fullmatch(r'[0-9a-f]{64}', attempt_hash)):
        return None
    legacy_ref = value.get('legacy_ref')
    if not isinstance(legacy_ref, str) or not re.fullmatch(r'[0-9a-f]{24}', legacy_ref):
        return None
    attempt = value.get('attempt')
    if attempt != UNKNOWN and (not isinstance(attempt, str) or not _TOKEN.fullmatch(attempt) or
                                not _public_attempt(attempt, head) or
                                digest(['origin-ci-attempt/v1', attempt]) != attempt_hash or
                                (attempt.lower() if re.fullmatch(r'[0-9a-fA-F]{24}', attempt) else
                                 hashlib.sha256(attempt.encode()).hexdigest()[:24]) != legacy_ref):
        return None
    return (project, source, pr, head, attempt_hash)


def run_ref(value):
    key = identity_key(value)
    return digest(['origin-ci-run/v1', *key])[:24] if key else None


def scalar(value):
    return value if (isinstance(value, str) and re.fullmatch(r'-?[0-9]{1,12}|true|false|nil', value)
                     and scrub(value, 32) == value) else UNKNOWN


def assertion(line, test, message, phase, log_line):
    test = test if scrub(test, 256) == test else UNKNOWN
    match = _PATH.search(line)
    relative = match[1] if match else None
    if relative and ('..' in relative.split('/') or '.' in relative.split('/') or
                     scrub(relative, 512) != relative):
        relative = None
    location = f'{relative}:{match[2]}' if relative else UNKNOWN
    got = expected = UNKNOWN
    operands = None
    oversized = len(message) > 4096
    if oversized:
        # Don't treat a truncated assertion as grammar or persist raw detail.
        message = 'Assertion detail exceeds bounded evidence.'
    if equal := _EQUAL.fullmatch(message):
        left, right, detail = equal.groups()
        operands = [scalar(value[9:-1] if value.startswith('Optional(') else value)
                    for value in (left, right)]
        # Equality itself is symmetric: no universal XCTest actual/expected
        # order exists. The known ACU hit-test assertion includes the actual
        # typed RPC response. Only that named check, relative source, phase
        # and a unique response code matching one operand justify roles.
        if (test == _ACU_HIT_TEST and relative == _ACU_HIT_FILE and phase == _ACU_PHASE and
                detail and detail.startswith('JSONRPCResponse(')):
            codes = _RPC_CODE.findall(detail)
            if len(codes) == 1 and UNKNOWN not in operands and operands.count(codes[0]) == 1:
                got = codes[0]
                expected = operands[1 - operands.index(got)]
    elif truth := _TRUTH.match(message):
        expected = truth[1].lower()
        got = 'false' if expected == 'true' else 'true'
    # Remove changing window IDs only from grouping hints, never evidence identity.
    clean = scrub(message, 480)
    normalized = re.sub(r'(?i)(\bwindow\s+)\d+', r'\1<id>', clean)
    pinned = re.search(r'Pinned AX window ([0-9]+) not found; refusing fallback to focused/first window', message)
    condition = 'pinned_ax_window_missing' if pinned else normalized
    fingerprint = digest(['xctest-assertion/v1', test, expected, got, operands, condition])
    if pinned:
        # CGWindowID is a nonzero unsigned 32-bit value, not an arbitrary
        # decimal string. Never persist an unbounded/raw special-case match.
        digits = pinned[1]
        window_id = (digits if re.fullmatch(r'[1-9][0-9]{0,9}', digits) and
                     int(digits) <= 2**32 - 1 and scrub(digits, 32) == digits else '[redacted]')
        fact = scrub(f'Pinned AX window {window_id} not found; refusing fallback to focused/first window', 160)
    else:
        fact = scrub(message, 160)
    return {'test': test, 'phase': phase, 'location': location, 'expected': expected, 'got': got,
            'fingerprint': fingerprint, 'observed': fact or UNKNOWN, 'log_line': log_line,
            **({'operands': operands} if operands is not None else {})}

# Closed, small unittest grammar: a single complete direct truth assertion
# from an explicitly failed Python test-file phase. No traceback payload,
# arbitrary assertion operands, source expression or absolute path persists.
_PY_FILE = re.compile(r'(?:plugins|scripts)/(?:[A-Za-z0-9_.+-]+/)*test_[A-Za-z0-9_]+\.py')
_PY_FAIL = re.compile(r'FAIL: (test_[A-Za-z0-9_]{1,128}) \(([A-Za-z_][A-Za-z0-9_]{0,79})\.([A-Za-z_][A-Za-z0-9_]{0,79})\.([A-Za-z_][A-Za-z0-9_]{0,129})\)')
_PY_FRAME = re.compile(r'File "([^"\r\n]{1,1024})", line ([1-9][0-9]{0,7}), in (test_[A-Za-z0-9_]{1,128})')
_PY_ASSERTION = re.compile(r'self\.assert(True|False)\(.{1,2048}\)')
_PY_SECRET_ID = re.compile(r'(?:^|[._/-])(?:sk|pk|rk|ghp|gho|ghs|xox[abpr]|glpat|AKIA)[-_A-Za-z0-9]{8,}')
_PY_ERROR = {'True': 'AssertionError: False is not true',
             'False': 'AssertionError: True is not false'}


def python_phase(phase):
    return (isinstance(phase, str) and len(phase) <= 256 and
            _PY_FILE.fullmatch(phase) is not None and
            not any(part in ('.', '..') for part in phase.split('/')) and
            scrub(phase, 256) == phase and _PY_SECRET_ID.search(phase) is None)


def python_assertion(phase, lines):
    """Return only exact completed one-failure unittest receipt, else no proof.

    The collector binds the block to matching nonzero phase exit receipts.
    A duplicate FAIL banner before the unittest separator is the runner's
    echo; multiple test blocks, extra errors, helper frames, malformed paths
    or arbitrary exception/source details remain unresolved.
    """
    if not python_phase(phase) or not 7 <= len(lines) <= 40:
        return None
    # Require the canonical unittest traceback block and finished summary.
    # Permit exactly one preceding runner banner of that same test.
    rows = [(number, raw.strip()) for number, raw in lines if raw.strip()]
    if len(rows) not in (10, 11):
        return None
    if len(rows) == 11:
        if not _PY_FAIL.fullmatch(rows[0][1]) or rows[0][1] != rows[2][1]:
            return None
        rows = rows[1:]
    if [rows[i][1] for i in (0, 2, 7)] != ['=' * 70, '-' * 70, '-' * 70]:
        return None
    if rows[3][1] != 'Traceback (most recent call last):':
        return None
    match = _PY_FAIL.fullmatch(rows[1][1])
    frame = _PY_FRAME.fullmatch(rows[4][1])
    expression = _PY_ASSERTION.fullmatch(rows[5][1])
    if not (match and frame and expression and rows[6][1] == _PY_ERROR[expression[1]] and
            re.fullmatch(r'Ran [1-9][0-9]{0,5} tests? in [0-9]{1,6}\.[0-9]{1,6}s', rows[8][1]) and
            rows[9][1] == 'FAILED (failures=1)'):
        return None
    method, module, klass, suffix = match.groups()
    raw_path, lineno, frame_method = frame.groups()
    if (method != suffix or method != frame_method or phase.rsplit('/', 1)[-1] != module + '.py' or
            any(part in ('.', '..') for part in raw_path.split('/')) or '\\' in raw_path or
            not (raw_path == phase or raw_path.startswith('/') and raw_path.endswith('/' + phase))):
        return None
    test = f'{module}.{klass}.{method}'
    if len(test) > 256 or scrub(test, 256) != test or _PY_SECRET_ID.search(test):
        return None
    # Accept only a syntactically single assertTrue/False expression; the
    # expression may contain arbitrary private literals but is never exposed.
    try:
        import ast
        expr = ast.parse(rows[5][1], mode='eval').body
    except (SyntaxError, ValueError, RecursionError):
        return None
    if (not isinstance(expr, ast.Call) or not isinstance(expr.func, ast.Attribute) or
            not isinstance(expr.func.value, ast.Name) or expr.func.value.id != 'self' or
            expr.func.attr != 'assert' + expression[1] or len(expr.args) != 1 or expr.keywords or
            isinstance(expr.args[0], ast.Starred)):
        return None
    expected = expression[1].lower()
    got = 'false' if expected == 'true' else 'true'
    location = f'{phase}:{lineno}'
    observed = _PY_ERROR[expression[1]]
    return {'test': test, 'phase': phase, 'location': location, 'expected': expected, 'got': got,
            'fingerprint': digest(['unittest-truth/v1', test, location, expected, got]),
            'observed': observed, 'log_line': rows[6][0], 'python_single_failure': True}
