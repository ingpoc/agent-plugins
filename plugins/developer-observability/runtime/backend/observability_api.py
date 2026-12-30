"""Bounded local MCP projections over prepared observations; no source collection."""
from __future__ import annotations

import base64
from collections import Counter
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import time
import subprocess
import sys
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .contract import safe_session_ref
from .finding_text import redact
from . import recommendations
from collector.scrub import scrub, scrub_detail
from collector import ci_evidence, qualification


NO_FINDINGS_HINT = (
    'No findings.json yet. This plugin reads a prepared findings.json written by the configured findings producer '
    'into the data directory (`runtime` in '
    '~/.config/developer-observability/config.json). Run `observability_collect` (or '
    '`bin/developer-observability collect --project-dir <dir>`) to produce findings with the bundled '
    'portable collector.')
# Daily collect keeps snapshots useful for a day; older than 24h is stale, never "no issues".
FRESH_MAX_AGE_S = 86400
STALE_NEXT_STEP = (
    'Snapshot is older than 24h (stale). Call observability_collect once, then re-query. '
    'Do not treat empty or low active counts as no issues while freshness is stale.')
KINDS = ('all', 'failure', 'latency_hotspot', 'redundancy', 'turn_latency', 'island_layout', 'storage')
# Local edit (0.1.7): issue pages accept up to 100 rows; larger requests clamp instead of failing.
MAX_ISSUES_LIMIT = 100
# Local edit (0.1.7): error hints name the real fix, not backend or Decider health.
NEXT_STEPS = {
        'tracker_unavailable': 'Confirm a change-list tracker exists for this project. This tool is read-only.',
    'invalid_session_ref': 'Select a session_ref returned by observability_sessions for this project.',
    'session_not_in_project': 'Refresh observability_sessions for this project and select a returned session_ref.',
    'invalid_limit': 'Pass limit as an integer: 1–100 for observability_sessions and observability_issues (larger issue limits are clamped), '
                     '1–10 for observability_inspect_issue.',
    'invalid_status': 'Use status all, active, recovered or stale.',
    'invalid_change_class': 'Use change_class new, recurring, resolved or carried.',
    'invalid_since': 'Pass since as an ISO-8601 timestamp.',
    'invalid_until': 'Pass until as an ISO-8601 timestamp.',
    'invalid_time_window': 'Pass since at or before until.',
    'invalid_issue_ids': 'Pass 1–5 full issue IDs returned by observability_issues.',
    'invalid_version_scope': 'Select an observed version and attribution from observability_version_scopes.',
    'version_scope_unavailable': 'Collect a new snapshot before requesting a version-scoped view.',
    'invalid_diagnosis': 'For issue expansion, pass project_id, issue_ids and snapshot_id from a diagnosis response.',
    'invalid_kind': 'Use kind all, failure, latency_hotspot, redundancy, turn_latency, island_layout or storage.',
    'unknown_project': 'Call observability_projects and use a returned project_id.',
    'snapshot_changed': 'Fetch a fresh diagnosis or restart the query without a cursor.',
    'ambiguous_issue_ref': 'Select the current replacement issue from observability_diagnose; the legacy reference is ambiguous.',
    'issue_not_in_project': 'Use a full issue_id returned by observability_issues for this project.',
}
def _slug(value):
    return re.sub(r'[^a-z0-9]+', '-', value.lower()).strip('-')[:64].strip('-')


class ObservabilityAPI:
    def __init__(self, runtime: Path, projects: dict, decider: Path | None, discover: bool = False, collected=None):
        self.runtime, self.decider, self.discover = Path(runtime), decider, discover
        # Local edit: the bundled portable collector writes its own findings.json, merged on read.
        self.collected = Path(collected) if collected else None
        self.configured = dict(projects)
        self.project_map = dict(projects)
        self.aliases = {}

    def _paths(self):
        paths = [self.runtime / 'findings.json']
        if self.collected is not None:
            paths.append(self.collected / 'findings.json')
        return paths

    def _findings_present(self):
        return any(path.is_file() for path in self._paths())

    def optional_services(self):
        collector = self.collected is not None and (self.collected / 'findings.json').is_file()
        return {'findings_producer': 'present' if (self.runtime / 'findings.json').is_file() else 'absent',
                'collector': 'present' if collector else 'absent',
                'decider': 'present' if self.decider and Path(self.decider).is_file() else 'absent',
                'signoz': 'not_used_by_read_side'}

    def _discovered(self, data):
        """Projects named by the findings themselves (reported label, else owner); configured IDs win."""
        if not self.discover:
            return {}
        labels = {label for entry in self.configured.values() for label in entry.get('labels', [])}
        owners = {owner for entry in self.configured.values() for owner in entry.get('owners', [])}
        found = {}
        for finding in data['findings']:
            if not isinstance(finding, dict):
                continue
            evidence = finding.get('latest_evidence')
            label = evidence.get('project') if isinstance(evidence, dict) else None
            owner = finding.get('owner_ref')
            if isinstance(label, str) and label and label != 'unknown':
                key = _slug(label)
                if key and label not in labels and key not in self.configured:
                    found.setdefault(key, {'label': label, 'labels': [], 'discovered': True})
                    if label not in found[key]['labels']:
                        found[key]['labels'].append(label)
            elif isinstance(owner, str) and owner.startswith('owner:') and owner not in owners:
                key = _slug(owner[6:])
                if key and key not in self.configured:
                    found.setdefault(key, {'label': owner[6:], 'owners': [], 'labels': [], 'discovered': True})
                    if owner not in found[key].setdefault('owners', []):
                        found[key]['owners'].append(owner)
        return found

    @staticmethod
    def _load(path):
        if not path.is_file():
            return None, b''
        if path.stat().st_size > 128_000_000:
            raise ValueError('backend_unavailable: prepared findings missing or oversized')
        raw = path.read_bytes()
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get('findings'), list):
            raise ValueError('backend_unavailable: invalid prepared findings')
        return data, raw

    @staticmethod
    def _load_sidecar(data, pointer):
        root = data.get('_sidecar_root')
        snapshot_id = data.get('snapshot_id')
        if not isinstance(root, Path) or not isinstance(pointer, str) or not isinstance(snapshot_id, str):
            raise ValueError('snapshot_changed: detail pointer is unavailable')
        path = (root / pointer).resolve()
        try:
            path.relative_to(root.resolve())
            if path.stat().st_size > 16_000_000:
                raise ValueError('snapshot_changed: detail sidecar exceeds its cap')
            detail = json.loads(path.read_text())
        except (OSError, ValueError, TypeError):
            raise ValueError('snapshot_changed: detail sidecar is missing or invalid') from None
        # Sidecars written since DO-21 carry no snapshot_id: their path names the snapshot.
        owner = detail.get('snapshot_id') if isinstance(detail, dict) else None
        if not isinstance(detail, dict) or (owner != snapshot_id if owner is not None
                                            else not pointer.startswith(f'snapshots/{snapshot_id}/')):
            raise ValueError('snapshot_changed: detail belongs to another snapshot')
        return detail

    def _read(self, project_id=None, version=None, attribution=None, *, ci_provenance=False, qualification_provenance=False):
        paths = self._paths()
        primary, primary_raw = self._load(paths[0])
        collected, collected_raw = self._load(paths[1]) if len(paths) > 1 else (None, b'')
        if primary is None and collected is None:
            raise ValueError('backend_unavailable: no findings.json')
        data = primary if primary is not None else collected
        sidecar_root = paths[0].parent if primary is not None else paths[1].parent
        if primary is not None and collected is not None:
            keys = {f.get('finding_key') for f in primary['findings'] if isinstance(f, dict)}
            data = {**primary, 'findings': primary['findings'] + [
                f for f in collected['findings'] if isinstance(f, dict) and f.get('finding_key') not in keys]}
            for field in ('session_timelines', 'session_index', 'version_scopes', 'task_index', 'task_gaps'):
                if field in collected:
                    data[field] = collected[field]
            # Coverage follows the current collect snapshot, the same source as
            # snapshot_id / freshness. A retired primary snapshot is mentioned
            # only when it is the data actually being served.
            for field in ('coverage', 'coverage_details', 'coverage_gaps', 'coverage_gap_scope'):
                if field in collected:
                    data[field] = collected[field]
            stamps = [d.get('generated_at') for d in (primary, collected) if isinstance(d.get('generated_at'), str)]
            data['generated_at'] = max(stamps) if stamps else None
            sidecar_root = paths[1].parent
            data['snapshot_id'] = collected.get('snapshot_id')
        data['_sidecar_root'] = sidecar_root
        data['sources'] = {'primary': primary.get('generated_at') if primary else None,
                           'collector': collected.get('generated_at') if collected else None}
        data['_collector_version_scopes'] = collected.get('version_scopes') if collected else None
        aliases = data.get('attribution_aliases')
        self.aliases = {k: v for k, v in aliases.items() if isinstance(k, str) and isinstance(v, str)} \
            if isinstance(aliases, dict) else {}
        self.project_map = {**self._discovered(data), **self.configured}
        revision = hashlib.sha256(primary_raw + b'\0' + collected_raw).hexdigest()
        if version is not None or attribution is not None:
            self._project(project_id)
            if attribution not in ('event', 'session_inferred', 'unknown') or (attribution == 'unknown') != (version is None):
                raise ValueError('invalid_version_scope: select an observed version and attribution, or unknown')
            if version is not None and (not isinstance(version, str) or not version or len(version) > 100):
                raise ValueError('invalid_version_scope: version must be a nonempty string up to 100 characters')
            if not collected or not isinstance(collected.get('version_scopes'), list):
                raise ValueError('version_scope_unavailable: collect a snapshot with version scopes')
            scopes = [s for s in collected['version_scopes'] if isinstance(s, dict)
                      and s.get('version') == version and s.get('attribution') == attribution
                      and self._matches({'owner_ref': 'owner:' + str(s.get('project', '')),
                                         'latest_evidence': {'project': s.get('project')}}, project_id)]
            scoped_findings, selected_scope = [], None
            for scope in scopes:
                if isinstance(scope.get('file'), str):
                    selected_scope = self._load_sidecar(data, scope['file'])
                    scoped_findings.extend(f for f in selected_scope.get('findings', []) if isinstance(f, dict))
                else:
                    selected_scope = scope
                    scoped_findings.extend(f for f in scope.get('findings', []) if isinstance(f, dict))
            data = {**data, 'findings': scoped_findings,
                    'coverage': {}, 'coverage_details': {}, 'coverage_gaps': [], 'coverage_gap_scope': 'unknown',
                    'sources': {'primary': primary.get('generated_at') if primary else None,
                                'collector': collected.get('generated_at')},
                    **({'_selected_scope': selected_scope} if selected_scope else {}),
                    'version_scope': {'version': version, 'attribution': attribution,
                                      'scope_present': bool(scopes), 'legacy_primary': 'excluded',
                                      'deployment_verified': False,
                                      'coverage_note': 'Other attribution scopes, collector health findings and legacy primary data are excluded; version-specific coverage is unknown. No findings does not prove success.'}}
            revision = hashlib.sha256((revision + json.dumps([project_id, version, attribution])).encode()).hexdigest()
        if ci_provenance:
            # The opt-in cause view must never inherit primary's override of
            # a collected issue. Scope sidecars are collected-only already.
            scoped = version is not None or attribution is not None
            ci_rows = (data['findings'] if scoped else collected['findings'] if collected else [])
            primary_rows = [] if scoped or not primary else primary['findings']
            ci_proofs, conflicts = {}, set()
            for row in ci_rows:
                if not isinstance(row, dict) or not isinstance(row.get('finding_key'), str):
                    continue
                key, proof = row['finding_key'], row.get('ci_evidence')
                if key in ci_proofs and ci_proofs[key] != proof:
                    conflicts.add(key)
                ci_proofs[key] = proof
            for row in primary_rows:
                if isinstance(row, dict) and isinstance(key := row.get('finding_key'), str) and key in ci_proofs:
                    if 'ci_evidence' in row and row.get('ci_evidence') != ci_proofs[key]:
                        conflicts.add(key)
            data['_ci_rows'] = ci_rows
            data['_ci_conflicts'] = conflicts
        if qualification_provenance:
            data['_qualification_index'] = collected.get('qualification_index') if collected else None
            data['_qualification_primary'] = primary.get('qualification_index') if primary else None
            data['_qualification_stamp'] = collected.get('generated_at') if collected else None
            data['_qualification_coverage'] = {
                field: collected.get(field, default) if collected else default
                for field, default in (('coverage', {}), ('coverage_details', {}),
                                       ('coverage_gaps', []), ('coverage_gap_scope', 'unknown'))
            }
        return data, revision

    def _fallback_project(self, label):
        """Local edit: worktree-style labels (`<project>-<task>`) and explicit aliases resolve to a project."""
        if not isinstance(label, str) or not label:
            return None
        if self.aliases.get(label) in self.project_map:
            return self.aliases[label]
        prefixes = [key for key in self.project_map if label.startswith(key + '-')]
        return max(prefixes, key=len) if prefixes else None

    def _empty(self, project_id=None, include_coverage=False):
        result = {'schema_version': 1, 'project_id': project_id, 'snapshot_id': None, 'generated_at': None,
                  'served_at': time.time(), 'freshness': 'unavailable', 'coverage': 'gaps: no snapshot',
                  'data_source': {'status': 'no_findings', 'hint': NO_FINDINGS_HINT},
                  'optional_services': self.optional_services()}
        if include_coverage:
            result.update(coverage_details={}, coverage_gaps=[], coverage_gap_scope='unknown', sources={})
        return result

    @staticmethod
    def _multiline(value, limit):
        return '\n'.join(redact(line, limit) for line in value.splitlines())[:limit]

    @staticmethod
    def _safe_time(value):
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                return None
            return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
        except ValueError:
            return None

    @classmethod
    def _safe_times(cls, values):
        if not isinstance(values, list):
            return []
        return [stamp for value in values[:4096] if (stamp := cls._safe_time(value)) is not None]

    def _project(self, project_id):
        if project_id not in self.project_map:
            raise ValueError('unknown_project: call observability_projects first')
        return self.project_map[project_id]

    def _matches(self, finding, project_id):
        self._project(project_id)
        owner = finding.get('owner_ref')
        owners = [key for key, entry in self.project_map.items() if owner in entry.get('owners', [])]
        if owners:
            return owners == [project_id]
        if owner == f'owner:{project_id}' and not self.project_map[project_id].get('owners'):
            return True
        label = finding.get('latest_evidence', {}).get('project')
        labels = [key for key, entry in self.project_map.items() if label in entry.get('labels', [])]
        if labels:
            return labels == [project_id]
        if label == project_id:
            return True
        return self._fallback_project(label) == project_id

    def _envelope(self, data, revision, project_id=None, include_coverage=False):
        stamp = data.get('generated_at')
        try:
            age = time.time() - datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()
            freshness = 'fresh' if 0 <= age <= FRESH_MAX_AGE_S else 'stale'
        except (ValueError, TypeError, AttributeError):
            freshness = 'unknown'
        raw_details = data.get('coverage_details', {})
        coverage_data = data.get('coverage') if isinstance(data.get('coverage'), dict) else {}
        try:
            generated_epoch = datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()
        except (ValueError, TypeError, AttributeError):
            generated_epoch = None
        coverage_details = {}
        if isinstance(raw_details, dict):
            for source, item in raw_details.items():
                if not isinstance(source, str) or not isinstance(item, dict):
                    continue
                last_event_at = self._safe_time(item.get('last_event_at'))
                try:
                    event_age = max(0, int(generated_epoch - datetime.fromisoformat(last_event_at.replace('Z', '+00:00')).timestamp()))
                except (ValueError, TypeError, AttributeError):
                    event_age = item.get('age_seconds') if type(item.get('age_seconds')) is int else None
                stale_after = item.get('stale_after_s') if isinstance(item.get('stale_after_s'), (int, float)) else 86400
                reported_status = item.get('status')
                status = ('missing' if item.get('missing') or item.get('status') == 'missing' else
                          reported_status if reported_status in ('io_error', 'skipped', 'deferred') else
                          'healthy_idle' if reported_status == 'healthy_idle' and item.get('read_in_collect') is True else
                          'collected' if item.get('read_in_collect') is True else
                          'stale' if event_age is not None and event_age > stale_after else
                          'collected' if coverage_data.get(source) == 'collected' else 'stale')
                coverage_details[redact(source, 40)] = {
                    'status': status,
                    'collector_heartbeat_at': self._safe_time(item.get('collector_heartbeat_at')) or 'unknown',
                    'last_event_at': last_event_at or 'unknown',
                    'last_received_at': self._safe_time(item.get('last_received_at')) or 'unknown',
                    'dropped_rows': item.get('dropped_rows') if isinstance(item.get('dropped_rows'), int)
                    and not isinstance(item.get('dropped_rows'), bool) and item.get('dropped_rows') >= 0 else 'unknown',
                    'read_in_collect': item.get('read_in_collect') is True,
                    'age_seconds': event_age, 'stale_after_s': stale_after,
                }
        legacy = {key for key, item in coverage_details.items()
                  if ':' not in key and not item.get('read_in_collect') and item.get('status') != 'missing'}
        activity_sources = [finding.get('source') for finding in data.get('findings', [])
                            if isinstance(finding, dict) and (project_id is None or self._matches(finding, project_id))]
        activity_sources += [row.get('source') for row in data.get('task_index', [])
                             if isinstance(row, dict) and (project_id is None or row.get('project') == project_id)]
        legacy_activity = project_id is None or any(
            isinstance(source, str) and (source == key or source.startswith(key + ':'))
            for source in activity_sources for key in legacy)
        project_sources = {key: value for key, value in coverage_data.items()
                           if isinstance(key, str) and key not in legacy and
                           (project_id is None or ':' in key and key.split(':', 1)[0] == project_id)}
        project_details = {key: value for key, value in coverage_details.items()
                           if project_id is None or ':' in key and key.split(':', 1)[0] == project_id
                           or key in legacy and legacy_activity}
        legacy_missing = sorted(legacy) if legacy_activity else []
        gaps = []
        gap_items = []
        for source, item in project_details.items():
            if source in legacy and not item.get('read_in_collect'):
                continue
            if item.get('status') not in ('collected', 'healthy_idle'):
                age = item.get('age_seconds')
                gap_items.append({'source': redact(source, 60),
                                  'status': redact(str(item.get('status', 'unknown')), 20),
                                  'age_seconds': age if isinstance(age, int) and not isinstance(age, bool) and age >= 0 else None})
                short = source.rsplit(':', 1)[-1]
                if item.get('status') == 'stale':
                    if isinstance(age, int) and not isinstance(age, bool) and age >= 0:
                        short += f" stale {age // 86400}d" if age >= 86400 else f" stale {age // 3600}h"
                    else:
                        short += ' stale'
                else:
                    short += f" {item.get('status', 'unknown')}"
                gaps.append(short)
        if not gaps:
            raw_gap_items = [item for item in data.get('coverage_gaps', []) if isinstance(item, dict)
                             and isinstance(item.get('source'), str)
                             and (project_id is None or item['source'] in project_details or
                                  ':' in item['source'] and item['source'].split(':', 1)[0] == project_id or
                                  item['source'] in legacy and legacy_activity)
                             and item['source'] not in legacy
                             and (item['source'] not in project_details or
                                  not project_details[item['source']].get('read_in_collect'))]
            gap_items = [{'source': redact(item['source'], 60),
                          'status': redact(str(item.get('status', 'unknown')), 20),
                          'age_seconds': item.get('age_seconds') if isinstance(item.get('age_seconds'), int)
                          and not isinstance(item.get('age_seconds'), bool) and item.get('age_seconds') >= 0 else None}
                         for item in raw_gap_items]
            gaps = [f"{item['source']} {item['status']}" for item in gap_items]
        if not gaps:
            gap_items = [{'source': redact(str(source), 60),
                          'status': redact(str(status), 20), 'age_seconds': None}
                         for source, status in project_sources.items() if status not in ('collected', 'healthy_idle') and
                         not (source in project_details and project_details[source].get('read_in_collect'))]
            gaps = [f"{item['source']} {item['status']}" for item in gap_items]
        legacy_gap = None
        if legacy_missing:
            stamps = [self._safe_time(project_details[key].get('collector_heartbeat_at')) for key in legacy_missing]
            try:
                legacy_age = max(0, int((generated_epoch - min(datetime.fromisoformat(x.replace('Z', '+00:00')).timestamp()
                                      for x in stamps if x and x != 'unknown')) // 86400))
                legacy_gap = f'legacy snapshot {legacy_age}d old ({len(legacy_missing)} sources)'
            except (ValueError, TypeError):
                legacy_gap = f'legacy snapshot ({len(legacy_missing)} sources)'
        coverage = (f"gaps: {'; '.join(gaps)}; {legacy_gap}" if gaps and legacy_gap else
                    f"gaps: {'; '.join(gaps)}" if gaps else legacy_gap or
                    f"ok {sum(value in ('collected', 'healthy_idle') for value in project_sources.values())}/{len(project_sources)} sources"
                    if project_sources else 'gaps: coverage unavailable')
        if len(coverage.encode('utf-8')) > 240:
            coverage = coverage.encode('utf-8')[:237].decode('utf-8', 'ignore') + '...'
        envelope = {'schema_version': 1, 'project_id': project_id, 'snapshot_id': revision,
                    'generated_at': stamp, 'served_at': time.time(), 'freshness': freshness,
                    'coverage': coverage[:280],
                    **({'version_scope': data['version_scope']} if 'version_scope' in data else {})}
        if freshness == 'stale':
            envelope['next_step'] = STALE_NEXT_STEP
        if include_coverage:
            envelope.update(coverage_details=project_details,
                            coverage_gaps=gap_items,
                            coverage_gap_scope=redact(str(data.get('coverage_gap_scope', 'unknown')), 200),
                            sources={key: self._safe_time(value) for key, value in (data.get('sources') or {}).items()
                                     if key in ('primary', 'collector')})
        return envelope

    def projects(self, include_coverage=False):
        if not self._findings_present():
            self.project_map = dict(self.configured)
            return {**self._empty(include_coverage=include_coverage), 'projects': [
                {'project_id': key, 'label': redact(config.get('label', key), 80),
                 'resolution_basis': 'configured_owner_or_reported_label', 'issue_count': 0, 'discovered': False}
                for key, config in self.configured.items()],
                'unassigned_issue_count': 0, 'unassigned_findings': [], 'unassigned_truncated': False}
        data, revision = self._read()
        rows = []
        assigned = set()
        for key, config in self.project_map.items():
            matches = [f for f in data['findings'] if self._matches(f, key)]
            assigned.update(f['finding_key'] for f in matches)
            rows.append({'project_id': key, 'label': redact(config.get('label', key), 80),
                         'resolution_basis': 'configured_owner_or_reported_label', 'issue_count': len(matches),
                         'discovered': bool(config.get('discovered'))})
        unassigned = [finding for finding in data['findings'] if finding['finding_key'] not in assigned]
        return {**self._envelope(data, revision, include_coverage=include_coverage), 'projects': rows,
                'data_source': {'status': 'findings_present'}, 'optional_services': self.optional_services(),
                'unassigned_issue_count': len(unassigned),
                'unassigned_findings': [{**self._summary(finding),
                    'reported_label': redact(finding.get('latest_evidence', {}).get('project', 'unknown'), 80),
                    'attribution_reason': self._attribution_reason(finding),
                    'details': self._unassigned_details(finding)} for finding in unassigned[:25]],
                'unassigned_truncated': len(unassigned) > 25}

    @staticmethod
    def _unassigned_details(finding):
        evidence = finding.get('latest_evidence')
        evidence = evidence if isinstance(evidence, dict) else {}
        return {'what_happened': redact(finding.get('what_happened'), 240),
                'first_error_line': redact(evidence.get('first_error_line'), 240),
                'tool': redact(evidence.get('tool'), 80), 'error_type': redact(evidence.get('error_type'), 80),
                'suggested_investigation': redact(finding.get('fix'), 240)}

    def _attribution_reason(self, finding):
        owner = finding.get('owner_ref')
        owners = [key for key, entry in self.project_map.items() if owner in entry.get('owners', [])]
        if len(owners) > 1:
            return 'ambiguous_owner_mapping'
        if owners:
            return 'owner_mapping_conflict'
        label = finding.get('latest_evidence', {}).get('project')
        labels = [key for key, entry in self.project_map.items() if label in entry.get('labels', [])]
        return 'ambiguous_reported_label' if len(labels) > 1 else 'no_owner_or_label_match'

    @staticmethod
    def _summary(finding):
        investigation = finding.get('mac_investigation', {})
        investigation = investigation if isinstance(investigation, dict) else {}
        summary = {'issue_id': finding['finding_key'], 'headline': redact(finding.get('headline'), 180),
                'source': redact(finding.get('source'), 40), 'status': finding.get('status', 'unknown'),
                'error_class': redact(finding.get('error_class'), 60), 'last_seen': finding.get('last_seen'),
                'failed_attempts': finding.get('failed_attempt_count', 0),
                'recovery_count': finding.get('confirmed_recovery_count', 0),
                'evidence_count': len(finding.get('evidence_event_ids', [])),
                'owner_ref': redact(finding.get('owner_ref', 'unknown'), 80),
                'owner_revision': redact(finding.get('revision', 'unknown'), 80),
                'owner_locator': redact(investigation.get('owner_locator', 'unknown'), 120),
                'workflow_id': redact(finding.get('workflow_id', 'unknown'), 80),
                'step_id': redact(finding.get('step_id', 'unknown'), 100),
                'first_seen': ObservabilityAPI._safe_time(finding.get('first_seen')) or 'unknown',
                **ObservabilityAPI._collector_fields(finding)}
        for field in ('pull_request', 'round', 'stage', 'plugin', 'change_class'):
            value = finding.get(field)
            if isinstance(value, (str, int)) and not isinstance(value, bool):
                summary[field] = value
        kind = summary.get('kind') or 'failure'
        count = finding.get('failed_attempt_count', 0)
        count = count if isinstance(count, int) and not isinstance(count, bool) else 0
        if kind in ('latency_hotspot', 'turn_latency'):
            latency = finding.get('latency') if isinstance(finding.get('latency'), dict) else {}
            sample = latency.get('n')
            summary['sample_count'] = sample if isinstance(sample, int) and not isinstance(sample, bool) else count
            summary['failed_attempts'] = 0
        elif kind == 'redundancy':
            redundancy = finding.get('redundancy') if isinstance(finding.get('redundancy'), dict) else {}
            sample = redundancy.get('occurrences')
            summary['sample_count'] = sample if isinstance(sample, int) and not isinstance(sample, bool) else count
            summary['failed_attempts'] = 0
        else:
            summary['failed_attempts'] = count
        return summary

    @staticmethod
    def _collector_fields(finding):
        """Local edit: finding kind plus bounded numeric latency/redundancy stats from the collector."""
        fields = {'kind': finding.get('kind') if finding.get('kind') in KINDS[1:] else 'failure'}
        def numbers(value, keys):
            if not isinstance(value, dict):
                return None
            out = {k: value[k] for k in keys if isinstance(value.get(k), (int, float)) and not isinstance(value.get(k), bool)}
            return out or None
        if latency := numbers(finding.get('latency'), ('p50_ms', 'p95_ms', 'max_ms', 'n', 'total_ms', 'threshold_ms')):
            fields['latency'] = latency
        if redundancy := numbers(finding.get('redundancy'), ('occurrences', 'bursts', 'wasted_ms')):
            pattern = finding['redundancy'].get('pattern')
            if isinstance(pattern, str):
                redundancy['pattern'] = redact(pattern, 20)
            fields['redundancy'] = redundancy
        def counts(value, size, width):
            if not isinstance(value, dict):
                return None
            out = {redact(str(k), width): v for k, v in list(value.items())[:size]
                   if isinstance(v, int) and not isinstance(v, bool)}
            return out or None
        if by_version := counts(finding.get('by_version'), 8, 40):
            fields['by_version'] = by_version
        change = finding.get('before_after')
        if isinstance(change, dict) and isinstance(change.get('version'), str) and all(
                isinstance(change.get(k), int) and not isinstance(change.get(k), bool) for k in ('before', 'after')):
            fields['before_after'] = {'version': redact(change['version'], 40), 'before': change['before'], 'after': change['after']}
        if logged_as := counts(finding.get('logged_as'), 6, 80):
            fields['logged_as'] = logged_as
        # Local edit (0.1.7): bounded downstream-effect counts for rolled-up failures.
        effects = finding.get('effects')
        if isinstance(effects, dict):
            summary = numbers(effects, ('count', 'incidents', 'calls', 'retries')) or {}
            if kinds := counts(effects.get('kinds'), 6, 80):
                summary['kinds'] = kinds
            if summary:
                fields['effects'] = summary
        # Local edit (0.1.7): bounded slow-turn summary.
        turn = finding.get('turn_latency')
        if isinstance(turn, dict):
            summary = numbers(turn, ('max_ms', 'slow_turns', 'threshold_ms')) or {}
            if isinstance(turn.get('session'), str):
                summary['session'] = redact(turn['session'], 40)
            turns = turn.get('turns')
            if isinstance(turns, list):
                summary['turns'] = [{
                    'turn': redact(str(item.get('turn', '')), 40),
                    'timestamp': ObservabilityAPI._safe_time(item.get('timestamp')) or 'unknown',
                    'version': redact(str(item.get('version') or 'unknown'), 40),
                    'metric': redact(str(item.get('metric') or 'unknown'), 40),
                    'ms': item.get('ms') if isinstance(item.get('ms'), (int, float)) and not isinstance(item.get('ms'), bool) else None,
                    'tools': [redact(str(tool), 40) for tool in item['tools'][:5]] if isinstance(item.get('tools'), list) else [],
                    'errors': item.get('errors') if isinstance(item.get('errors'), int) and not isinstance(item.get('errors'), bool) else 0,
                } for item in turns[:3] if isinstance(item, dict)]
            if summary:
                fields['turn_latency'] = summary
        # Local edit (0.1.7): bounded island-layout violation summary.
        layout = finding.get('island_layout')
        if isinstance(layout, dict):
            summary = {}
            if isinstance(layout.get('overlay_kind'), str):
                summary['overlay_kind'] = redact(layout['overlay_kind'], 40)
            if isinstance(layout.get('violation'), str):
                summary['violation'] = redact(layout['violation'], 20)
            if isinstance(layout.get('max_overflow_pt'), (int, float)) and not isinstance(layout.get('max_overflow_pt'), bool):
                summary['max_overflow_pt'] = layout['max_overflow_pt']
            if triggers := counts(layout.get('triggers'), 8, 20):
                summary['triggers'] = triggers
            occurrences = layout.get('occurrences')
            if isinstance(occurrences, list):
                summary['occurrences'] = []
                for item in occurrences[:10]:
                    if not isinstance(item, dict):
                        continue
                    row = {'timestamp': ObservabilityAPI._safe_time(item.get('timestamp')) or 'unknown',
                           'version': redact(str(item.get('version') or 'unknown'), 40),
                           'version_attribution': item.get('version_attribution') if item.get('version_attribution') in ('event', 'session_inferred', 'unknown') else 'unknown',
                           'trigger': redact(str(item.get('trigger') or 'unknown'), 20)}
                    for name in ('bounds', 'rect'):
                        if isinstance(item.get(name), dict):
                            row[name] = numbers(item[name], ('x', 'y', 'w', 'h')) or {}
                    if isinstance(item.get('overflow_pt'), (int, float)) and not isinstance(item['overflow_pt'], bool):
                        row['overflow_pt'] = item['overflow_pt']
                    summary['occurrences'].append(row)
            if summary:
                fields['island_layout'] = summary
        # Local edit (0.1.8): bounded storage-size summary.
        store = finding.get('storage')
        if isinstance(store, dict) and isinstance(store.get('path'), str):
            fields['storage'] = {'path': redact(store['path'], 80)}
            for key in ('bytes', 'warn_bytes'):
                if isinstance(store.get(key), int) and not isinstance(store.get(key), bool):
                    fields['storage'][key] = store[key]
        if isinstance(finding.get('condition'), str):
            fields['condition'] = redact(finding['condition'], 40)
        if isinstance(finding.get('rank'), int) and not isinstance(finding.get('rank'), bool):
            fields['rank'] = finding['rank']
        return fields

    @staticmethod
    def _page(items, cursor, revision, scope, limit):
        # Local edit (0.1.7): the page size cap moved to issues(); larger values already clamped.
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError('invalid_limit: use an integer 1–100')
        offset = 0
        if cursor:
            try:
                if len(cursor) > 1024:
                    raise ValueError()
                payload = json.loads(base64.urlsafe_b64decode(cursor))
                if not isinstance(payload, list) or len(payload) != 3:
                    raise ValueError()
                if payload[:2] != [revision, scope]:
                    raise ValueError()
                offset = payload[2]
                if not isinstance(offset, int) or isinstance(offset, bool) or not 0 <= offset <= len(items):
                    raise ValueError()
            except (ValueError, TypeError, IndexError, UnicodeError):
                raise ValueError('snapshot_changed: restart this query without a cursor') from None
        end = offset + limit
        next_cursor = base64.urlsafe_b64encode(json.dumps([revision, scope, end]).encode()).decode() if end < len(items) else None
        return items[offset:end], next_cursor

    @staticmethod
    def _task_cursor(cursor, snapshot_id, project_id, run_ref, step_ref, facet, count):
        scope = [snapshot_id, project_id, run_ref, step_ref, facet]
        if cursor is None:
            return 0, None
        try:
            if not isinstance(cursor, str) or len(cursor) > 1024:
                raise ValueError()
            decoded = base64.urlsafe_b64decode(cursor.encode()).decode()
            payload = json.loads(decoded)
            if not isinstance(payload, list) or len(payload) != 6:
                raise ValueError()
            if payload[0] != snapshot_id:
                return None, 'snapshot_changed'
            if payload[:5] != scope:
                return None, 'invalid_cursor'
            offset = payload[5]
            if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= count:
                raise ValueError()
            return offset, None
        except (ValueError, TypeError, UnicodeError, AttributeError, json.JSONDecodeError):
            return None, 'invalid_cursor'

    @staticmethod
    def _task_next_cursor(snapshot_id, project_id, run_ref, step_ref, facet, position):
        payload = [snapshot_id, project_id, run_ref, step_ref, facet, position]
        return base64.urlsafe_b64encode(json.dumps(payload, separators=(',', ':')).encode()).decode()

    @staticmethod
    def _task_gap(code, snapshot_id=None, **details):
        actions = {
            'snapshot_changed': 'Restart the task query from observability_tasks.',
            'invalid_cursor': 'Restart the task query without this cursor.',
            'run_ref_missing': 'Emit run_id and use its projected run_ref.',
            'ambiguous_run_ref': 'Select an exact run reference from observability_tasks; the old attempt maps to multiple runs.',
            'step_ref_missing': 'Emit a stable step_ref for each task event.',
            'not_in_scope': 'Use a supported task facet or inspect the owning runtime.',
        }
        return {'snapshot_id': snapshot_id, 'gap': {'code': code,
                'next_action': actions.get(code, 'Refresh the task index and retry.'), **details}}

    @staticmethod
    def _task_facets(events):
        kinds = set()
        for event in events:
            data = event.get('data') if isinstance(event.get('data'), dict) else {}
            if data:
                kinds.add('arguments')
            if event.get('error_type') or event.get('message'):
                kinds.add('error')
            if any(key in data for key in ('target', 'expected_target', 'found_target', 'match_count',
                                           'near_miss_count', 'matching_targets', 'near_miss_targets', 'url')):
                kinds.add('observation')
            if any(key in data for key in ('query_terms', 'invalid_query_terms', 'selected_id')):
                kinds.add('ledger_record')
            if any(key in data for key in ('cancel', 'cancel_ack', 'cancel_state', 'queued_action',
                                           'queued_action_suppressed', 'target_run_ref')):
                kinds.add('cancellation')
            if 'lease' in data:
                kinds.add('lease')
        kinds.add('raw')
        order = ('arguments', 'error', 'observation', 'ledger_record', 'cancellation', 'lease', 'raw')
        return ','.join(facet for facet in order if facet in kinds)

    def issues(self, project_id, status='all', cursor=None, limit=20, kind='all', version=None, attribution=None,
               include_coverage=False, pull_request=None, round=None, stage=None, plugin=None,
               change_class=None, since=None, until=None):
        # Local edit (0.1.7): validate the page size first, even for a project with no findings, and clamp.
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ValueError('invalid_limit: use an integer 1–100')
        limit_note = None
        if limit > MAX_ISSUES_LIMIT:
            limit = MAX_ISSUES_LIMIT
            limit_note = 'limit clamped to 100 (the maximum)'
        if kind not in KINDS:
            raise ValueError('invalid_kind: use all, failure, latency_hotspot, redundancy, turn_latency, island_layout or storage')
        if status not in ('all', 'active', 'recovered', 'stale'):
            raise ValueError('invalid_status')
        if change_class is not None and change_class not in ('new', 'recurring', 'resolved', 'carried'):
            raise ValueError('invalid_change_class: use new, recurring, resolved or carried')
        window = {}
        for name, value in (('since', since), ('until', until)):
            if value is not None:
                try:
                    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    window[name] = parsed
                except (ValueError, TypeError, AttributeError):
                    raise ValueError(f'invalid_{name}: use an ISO-8601 timestamp') from None
        if 'since' in window and 'until' in window and window['since'] > window['until']:
            raise ValueError('invalid_time_window: since must be before until')
        filters = {'pull_request': pull_request, 'round': round, 'stage': stage, 'plugin': plugin,
                   'kind': None if kind == 'all' else kind, 'status': None if status == 'all' else status,
                   'change_class': change_class, 'since': since, 'until': until}
        if not self._findings_present():
            if version is not None or attribution is not None:
                raise ValueError('version_scope_unavailable: collect a snapshot with version scopes')
            self.project_map = dict(self.configured)
            self._project(project_id)
            return {**self._empty(project_id, include_coverage), 'issues': [], 'total': 0, 'active': 0, 'next_cursor': None, 'by_kind': {},
                    'by_status': {}, 'by_source': {}, 'slowest': [], 'top_failures': [], 'limit': limit,
                    'unstamped_count': 0, 'stamp_gaps': {}, 'round_timeline': [],
                    **({'limit_note': limit_note, 'limits': [limit_note]} if limit_note else {})}
        data, revision = self._read(project_id, version, attribution)
        self._project(project_id)
        project_rows = [f for f in data['findings'] if isinstance(f, dict) and self._matches(f, project_id)]
        stamp_gaps = {}
        unstamped_count = 0
        rows = []
        for finding in project_rows:
            missing = self._missing_filter_dimensions(finding, filters)
            if missing:
                unstamped_count += 1
                for dimension in missing:
                    stamp_gaps[dimension] = stamp_gaps.get(dimension, 0) + 1
            if not self._matches_issue_filters(finding, filters, window):
                continue
            rows.append(self._summary(finding))
        by_kind = {}
        for row in rows:
            by_kind[row['kind']] = by_kind.get(row['kind'], 0) + 1
        slowest = sorted((r for r in rows if 'latency' in r), key=lambda r: r['latency'].get('p95_ms', 0), reverse=True)[:5]
        slowest = [{key: r[key] for key in ('issue_id', 'step_id', 'headline', 'latency')} for r in slowest]
        top = sorted((r for r in rows if r['kind'] == 'failure'), key=lambda r: r.get('failed_attempts') or 0, reverse=True)[:5]
        top_failures = [{key: r[key] for key in ('issue_id', 'step_id', 'headline', 'failed_attempts', 'last_seen')} for r in top]
        if kind != 'all':
            rows = [row for row in rows if row['kind'] == kind]
        # Counts describe exactly the rows this query pages through: total == sum(by_status) == sum(by_source).
        by_status, by_source = {}, {}
        for row in rows:
            by_status[row['status']] = by_status.get(row['status'], 0) + 1
            origin = 'collector' if str(row['issue_id']).startswith('col-') else 'primary'
            by_source[origin] = by_source.get(origin, 0) + 1
        rows.sort(key=lambda f: (f.get('last_seen') or '', f['issue_id']), reverse=True)
        query_scope = json.dumps([project_id, filters], sort_keys=True, separators=(',', ':'))
        page, next_cursor = self._page(rows, cursor, revision, query_scope, limit)
        round_timeline = self._round_timeline(data, pull_request, round)
        return {**self._envelope(data, revision, project_id, include_coverage), 'issues': page, 'total': len(rows),
                'active': by_status.get('active', 0), 'next_cursor': next_cursor, 'by_kind': by_kind,
                'by_status': by_status, 'by_source': by_source, 'slowest': slowest, 'top_failures': top_failures,
                'limit': limit, 'unstamped_count': unstamped_count, 'stamp_gaps': stamp_gaps,
                'round_timeline': round_timeline,
                **({'limit_note': limit_note, 'limits': [limit_note]} if limit_note else {})}

    @staticmethod
    def _issue_stamp(finding, dimension):
        """Read only explicit row stamps; absent or malformed metadata stays unknown."""
        value = finding.get(dimension)
        if value is None and isinstance(finding.get('tracking'), dict):
            value = finding['tracking'].get(dimension)
        if dimension == 'pull_request' and isinstance(value, dict):
            value = value.get('number', value.get('id'))
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return None
        text = str(value).strip()
        return text or None

    @classmethod
    def _matches_issue_filters(cls, finding, filters, window):
        for dimension in ('pull_request', 'round', 'stage', 'plugin', 'kind', 'status', 'change_class'):
            wanted = filters.get(dimension)
            if wanted is None:
                continue
            actual = cls._issue_stamp(finding, dimension)
            if actual is None or str(actual).casefold() != str(wanted).casefold():
                return False
        if 'since' in window or 'until' in window:
            stamp = finding.get('last_seen') or finding.get('timestamp') or finding.get('at')
            try:
                observed = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
                if observed.tzinfo is None:
                    observed = observed.replace(tzinfo=timezone.utc)
                if observed.tzinfo is None:
                    observed = observed.replace(tzinfo=timezone.utc)
            except (ValueError, TypeError, AttributeError):
                return False
            if 'since' in window and observed < window['since']:
                return False
            if 'until' in window and observed > window['until']:
                return False
        return True

    @classmethod
    def _missing_filter_dimensions(cls, finding, filters):
        missing = []
        for dimension in ('pull_request', 'round', 'stage', 'plugin', 'kind', 'status', 'change_class'):
            if filters.get(dimension) is not None and cls._issue_stamp(finding, dimension) is None:
                missing.append(dimension)
        if (filters.get('since') is not None or filters.get('until') is not None) and not (
                finding.get('last_seen') or finding.get('timestamp') or finding.get('at')):
            missing.append('time')
        elif filters.get('since') is not None or filters.get('until') is not None:
            stamp = finding.get('last_seen') or finding.get('timestamp') or finding.get('at')
            try:
                datetime.fromisoformat(stamp.replace('Z', '+00:00'))
            except (ValueError, TypeError, AttributeError):
                missing.append('time')
        return missing

    @staticmethod
    def _round_timeline(data, pull_request, round):
        """Project optional snapshot step/job rows without inventing missing timeline data."""
        timeline = data.get('round_timeline')
        if not isinstance(timeline, list):
            timeline = []
            containers = [data]
            if isinstance(data.get('tracking'), dict):
                containers.append(data['tracking'])
            if isinstance(data.get('rounds'), list):
                for round_row in data['rounds']:
                    if isinstance(round_row, dict):
                        for field in ('steps', 'jobs'):
                            values = round_row.get(field)
                            if isinstance(values, list):
                                timeline.extend({**row, 'round': row.get('round', round_row.get('round')),
                                                 'pull_request': row.get('pull_request', round_row.get('pull_request')),
                                                 'timeline_type': field[:-1]}
                                                for row in values if isinstance(row, dict))
            for container in containers:
                for field in ('steps', 'jobs'):
                    values = container.get(field)
                    if isinstance(values, list):
                        timeline.extend({**row, 'timeline_type': field[:-1]} for row in values if isinstance(row, dict))
        result = []
        for row in timeline:
            if not isinstance(row, dict):
                continue
            if pull_request is not None and ObservabilityAPI._issue_stamp(row, 'pull_request') != str(pull_request):
                continue
            if round is not None and ObservabilityAPI._issue_stamp(row, 'round') != str(round):
                continue
            item = {key: (redact(row[key], 120) if isinstance(row[key], str) else row[key])
                    for key in ('round', 'pull_request', 'stage', 'step', 'job', 'name', 'status', 'outcome',
                                'result', 'tokens', 'tokens_used', 'token_count', 'total_tokens', 'effective_tokens',
                                'input_tokens', 'output_tokens', 'total_input_tokens', 'total_output_tokens',
                                'started_at', 'finished_at', 'duration_ms', 'timeline_type')
                    if key in row and (isinstance(row[key], (str, int, float, bool)) or row[key] is None)}
            if item:
                result.append(item)
        return result

    # Local edit (0.1.19): one-call triage and bounded batch inspection, so an agent does not page
    # projects -> issues -> inspect for every candidate before it can name the next action.
    MAX_BRIEF_TOP = 20
    MAX_BATCH_ISSUES = 5
    ENVELOPE_FIELDS = ('schema_version', 'project_id', 'snapshot_id', 'generated_at', 'served_at',
                       'freshness', 'coverage', 'coverage_gaps', 'coverage_details', 'coverage_gap_scope',
                       'limits', 'data_source', 'optional_services', 'sources', 'version_scope')

    @staticmethod
    def _brief_score(finding):
        """Ranking score for the brief. The basis is reported; the score is not a verdict."""
        kind = finding.get('kind') or 'failure'

        def number(value):
            return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

        if kind == 'failure':
            return number(finding.get('failed_attempt_count')), 'failed_attempts'
        if kind == 'turn_latency':
            return number((finding.get('turn_latency') or {}).get('max_ms')), 'max_turn_ms'
        if kind == 'latency_hotspot':
            return number((finding.get('latency') or {}).get('p95_ms')), 'p95_ms'
        if kind == 'redundancy':
            return number((finding.get('redundancy') or {}).get('wasted_ms')), 'wasted_ms'
        if kind == 'storage':
            return number((finding.get('storage') or {}).get('bytes')), 'bytes'
        return number((finding.get('island_layout') or {}).get('max_overflow_pt')), 'max_overflow_pt'

    def _brief_issue(self, finding):
        summary = self._summary(finding)
        score, basis = self._brief_score(finding)
        return {'issue_id': summary['issue_id'], 'kind': summary['kind'], 'status': summary['status'],
                'headline': summary['headline'], 'score': score, 'score_basis': basis,
                'last_seen': summary['last_seen'], 'evidence_count': summary['evidence_count'],
                'source': summary['source'], 'owner_ref': summary['owner_ref'],
                'owner_locator': summary['owner_locator']}

    def _brief_blocks(self, findings, top):
        """At most `top` rows per bucket, so one brief cannot become an unpaged issue list."""
        blocks = {'top_failures': [], 'slowest': [], 'redundancy': [], 'layout': [], 'storage': []}
        for finding in findings:
            kind = finding.get('kind') or 'failure'
            row = self._brief_issue(finding)
            if kind == 'failure':
                blocks['top_failures'].append(row)
            elif kind in ('latency_hotspot', 'turn_latency'):
                blocks['slowest'].append(row)
            elif kind == 'redundancy':
                blocks['redundancy'].append(row)
            elif kind == 'storage':
                blocks['storage'].append(row)
            else:
                blocks['layout'].append(row)
        for rows in blocks.values():
            rows.sort(key=lambda row: (row['status'] == 'active', row['score'], row['last_seen'] or ''), reverse=True)
            del rows[top:]
        return {key: rows for key, rows in blocks.items() if rows}

    @staticmethod
    def _brief_counts(rows):
        by_kind, by_status = {}, {}
        for row in rows:
            by_kind[row['kind']] = by_kind.get(row['kind'], 0) + 1
            by_status[row['status']] = by_status.get(row['status'], 0) + 1
        return {'total': len(rows), 'active': by_status.get('active', 0),
                'by_kind': by_kind, 'by_status': by_status}

    @staticmethod
    def _brief_digest(rows, blocks):
        counts = ObservabilityAPI._brief_counts(rows)
        kinds = ', '.join(f'{kind} {count}' for kind, count in sorted(counts['by_kind'].items()))
        lines = [f'{counts["total"]} findings, {counts["active"]} active' + (f' ({kinds})' if kinds else '')]
        for block, label in (('top_failures', 'top failure'), ('slowest', 'slowest'),
                             ('redundancy', 'most wasted'), ('layout', 'layout'), ('storage', 'storage')):
            if rows := blocks.get(block):
                lines.append(f'{label}: {rows[0]["headline"]} [{rows[0]["issue_id"]}]')
        return lines

    def _brief_overview(self, top):
        if not self._findings_present():
            return {**self.projects(), 'brief': {'scope': 'all_projects', 'top': top,
                                                 'digest': ['No findings.json yet; call observability_collect once.'],
                                                 'projects': []}}
        data, revision = self._read()
        projects, assigned, digest = [], set(), []
        for key, config in self.project_map.items():
            matches = [finding for finding in data['findings'] if self._matches(finding, key)]
            assigned.update(finding['finding_key'] for finding in matches)
            rows = [self._summary(finding) for finding in matches]
            blocks = self._brief_blocks(matches, 1)
            ranked = next(iter(blocks.values()), [])
            top_issue = ranked[0] if ranked else None
            counts = self._brief_counts(rows)
            projects.append({'project_id': key, 'label': redact(config.get('label', key), 80),
                             'issue_count': counts['total'], 'active_count': counts['active'],
                             'by_kind': counts['by_kind'], 'example_issue': top_issue})
            if matches:
                digest.append(f'{key}: {counts["total"]} findings, {counts["active"]} active'
                              + (f'; example {top_issue["headline"]}' if top_issue else ''))
        unassigned = [finding for finding in data['findings'] if finding['finding_key'] not in assigned]
        if unassigned:
            digest.append(f'{len(unassigned)} unassigned findings; configure projects or enable discovery')
        return {**self._envelope(data, revision), 'projects': projects,
                'data_source': {'status': 'findings_present'}, 'optional_services': self.optional_services(),
                'unassigned_issue_count': len(unassigned),
                'brief': {'scope': 'all_projects', 'top': top, 'digest': digest,
                          'projects': projects}}

    def version_scopes(self, project_id, include_coverage=False):
        data, revision = self._read()
        self._project(project_id)
        collector_scopes = data.get('_collector_version_scopes')
        if not isinstance(collector_scopes, list):
            raise ValueError('version_scope_unavailable: collect a snapshot with version scopes')
        scopes = [{'version': s['version'], 'attribution': s['attribution']} for s in collector_scopes
                  if isinstance(s, dict) and 'version' in s and 'attribution' in s and self._matches({'owner_ref': 'owner:' + str(s.get('project', '')),
                                    'latest_evidence': {'project': s.get('project')}}, project_id)]
        return {**self._envelope(data, revision, project_id, include_coverage), 'version_scopes': scopes,
                'note': 'Observed versions are not verified deployments; legacy primary data is excluded from scoped views.'}

    def brief(self, project_id=None, top=5, version=None, attribution=None, include_coverage=False):
        """One bounded triage call: counts, ranked blocks and a digest."""
        if not isinstance(top, int) or isinstance(top, bool) or not 1 <= top <= self.MAX_BRIEF_TOP:
            raise ValueError(f'invalid_limit: brief top must be an integer 1–{self.MAX_BRIEF_TOP}')
        if project_id is None:
            if version is not None or attribution is not None:
                raise ValueError('invalid_version_scope: select a project first')
            result = self._brief_overview(top)
            if include_coverage:
                result.update(coverage_details={}, coverage_gaps=[], coverage_gap_scope='unknown', sources={})
            return result
        data, revision = self._read(project_id, version, attribution)
        self._project(project_id)
        findings = [finding for finding in data['findings'] if self._matches(finding, project_id)]
        rows = [self._summary(finding) for finding in findings]
        blocks = self._brief_blocks(findings, top)
        envelope = self._envelope(data, revision, project_id, include_coverage)
        digest = self._brief_digest(rows, blocks)
        if envelope.get('freshness') == 'stale':
            digest = ['STALE: snapshot older than 24h; collect before concluding there are no issues.', *digest]
        result = {**envelope,
                  'brief': {'scope': project_id, 'top': top, 'counts': self._brief_counts(rows),
                            'digest': digest, **blocks}}
        result.setdefault(
            'next_step',
            'Expand selected issue IDs with observability_diagnose and this snapshot_id, then verify in the owning project.')
        return result

    def diagnose(self, project_id=None, issue_ids=None, snapshot_id=None, top=5, include_diagnostics=False,
                 version=None, attribution=None, include_coverage=False):
        if issue_ids is None:
            if snapshot_id is not None or include_diagnostics is not False:
                raise ValueError('invalid_diagnosis: snapshot and diagnostics require issue IDs')
            return self.brief(project_id, top, version, attribution, include_coverage)
        if not isinstance(project_id, str) or not isinstance(snapshot_id, str):
            raise ValueError('invalid_diagnosis: expansion requires project and snapshot ID')
        return self.inspect_many(project_id, issue_ids, limit=5, include_diagnostics=include_diagnostics,
                                 snapshot_id=snapshot_id, version=version, attribution=attribution,
                                 include_coverage=include_coverage)

    def qualification(self, project_id, run_ref=None, cell=None, snapshot_id=None):
        """One prepared opt-in qualification run, distinct from CI evidence."""
        if not isinstance(project_id, str) or not project_id or scrub(project_id, 30) != project_id:
            raise ValueError('invalid_diagnosis: project required')
        if run_ref is not None and not (isinstance(run_ref, str) and re.fullmatch(r'[a-f0-9]{24}', run_ref)):
            raise ValueError('invalid_task_ref: exact qualification run required')
        if cell is not None and (not isinstance(cell, str) or cell not in qualification.CELLS or run_ref is None):
            raise ValueError('invalid_diagnosis: select one cell and exact run')
        data, revision = self._read(project_id, qualification_provenance=True)
        self._project(project_id)
        if snapshot_id is not None and snapshot_id != revision:
            raise ValueError('snapshot_changed: select from current snapshot')
        base = {'schema': 'qualification-run/v1', 'project': project_id, 'snapshot': revision,
                'rebuild_gate': 'hold_incomplete', 'release_gate': 'hold', 'replay': False}
        index = data['_qualification_index']
        if not isinstance(index, dict) or not isinstance(index.get('sources'), dict) or not isinstance(index.get('runs'), dict):
            return {**base, 'gap': 'qualification_source_unavailable'}
        declared = {source: item for source, item in index['sources'].items()
                    if isinstance(source, str) and len(source) <= 40 and scrub(source, 40) == source
                    and isinstance(item, dict) and item.get('project') == project_id and source.startswith(project_id + ':')}
        if not declared:
            return {**base, 'gap': 'qualification_source_unavailable'}
        if any(x.get('collision') is not False for x in declared.values()):
            return {**base, 'gap': 'qualification_source_collision'}
        # Prepared source coverage, not a re-open of source logs. Source-age
        # uses the actual collected snapshot and never a newer primary stamp.
        coverage = self._envelope({**data, **data['_qualification_coverage'],
                                   'generated_at': data['_qualification_stamp']}, revision, project_id, True)
        source_states = {}
        for source in declared:
            info = coverage.get('coverage_details', {}).get(source, {})
            state = info.get('status', 'unknown')
            if state in ('collected', 'healthy_idle', 'fresh', 'quiet') and info.get('read_in_collect') is not True:
                state = 'unknown'
            if state in ('collected', 'healthy_idle', 'fresh', 'quiet'):
                last = info.get('last_event_at')
                age = time.time() - qualification._time(last) if qualification._time(last) is not None else None
                threshold = info.get('stale_after_s', 86400)
                if age is None:
                    state = 'quiet' if info.get('read_in_collect') is True else 'unknown'
                elif age < 0:
                    state = 'unknown'
                elif type(threshold) in (int, float) and age > threshold:
                    state = 'stale'
                else:
                    state = 'fresh'
            if state not in ('missing', 'io_error', 'skipped', 'deferred', 'quiet', 'unknown', 'fresh', 'stale'):
                state = 'unknown'
            source_states[source] = state
        if index.get('overflow') is not False:
            return {**base, 'gap': 'qualification_index_overflow', 'source_states': source_states}
        runs = {ref: run for ref, run in index['runs'].items()
                if isinstance(run, dict) and run.get('project') == project_id and run.get('source') in declared
                and qualification.validated_run(ref, run) is not None}
        if run_ref is None:
            if len(runs) != 1:
                return {**base, 'gap': 'select_qualification_run' if runs else 'qualification_no_run',
                        'run_count': len(runs), 'runs': sorted(runs)[:8], 'omitted_runs': max(0, len(runs) - 8),
                        'source_states': source_states}
            run_ref = next(iter(runs))
        run = runs.get(run_ref)
        if run is None:
            return {**base, 'gap': 'qualification_run_unavailable', 'source_states': source_states}
        source = run['source']
        state = source_states[source]
        base.update(run_ref=run_ref, source=source, source_state=state)
        primary = data['_qualification_primary']
        primary_rows = primary.get('runs') if isinstance(primary, dict) else None
        conflict = isinstance(primary_rows, dict) and run_ref in primary_rows and primary_rows[run_ref] != run
        if conflict or run['conflict']:
            return {**base, 'gap': 'qualification_receipt_conflict'}
        row = next(iter(run['records'].values()))
        oldest_run_ts = min(qualification._time(r['ts']) for r in run['records'].values())
        newest_run_ts = max(qualification._time(r['ts']) for r in run['records'].values())
        run_age = time.time() - oldest_run_ts
        run_fresh = ('fresh' if 0 <= run_age <= FRESH_MAX_AGE_S and newest_run_ts <= time.time()
                      else 'stale' if run_age > FRESH_MAX_AGE_S else 'unknown')
        base.update(build=row['build'], version=row['version'], contract=row['contract'],
                    freshness='unknown' if row['origin'] == 'historical' else run_fresh)
        if row['origin'] == 'historical':
            base.update(original_run='unknown', observed_time='unknown')
        snapshot_freshness = coverage.get('freshness', 'unknown')
        if snapshot_freshness != 'fresh':
            base['snapshot_freshness'] = snapshot_freshness
        if cell is not None:
            return {**base, **qualification.detail(run_ref, run, cell)}
        summary = qualification.overview(run)
        if state != 'fresh' or base['freshness'] != 'fresh' or snapshot_freshness != 'fresh':
            summary['rebuild_gate'] = 'hold_incomplete'
            summary['release_gate'] = 'hold'
        # Every cell remains explicitly classified; compact clues optional.
        # The server may trim only clues to fit actual MCP wire cap.
        clues = [[c, observation, qualification.clue(run['records'][c])] for c, _status, observation, _reason in sorted(
            summary.pop('blockers'), key=lambda item: ({'false_success': 0, 'failure': 1, 'unverified': 2, 'blocked': 3}.get(item[1], 4), item[0]))]
        cells = {key: qualification.cell_status(run['records'][key]) if key in run['records'] else 'untested'
                 for key in qualification.CELLS}
        groups = {state: [c for c, status in cells.items() if status == state]
                  for state in sorted(set(cells.values()))}
        summary.pop('untested'); summary.pop('passed')
        summary['cells'] = groups
        summary['clues'] = clues
        summary['omitted_clues'] = 0
        return {**base, **summary}

    def cause(self, project_id, issue_ids=None, snapshot_id=None, run_ref=None, version=None, attribution=None):
        """One bounded exact CI cause receipt from the prepared project snapshot."""
        if not isinstance(project_id, str) or not project_id or redact(project_id, 256) != project_id:
            raise ValueError('invalid_diagnosis: a project is required')
        if issue_ids is not None and (not isinstance(issue_ids, list) or len(issue_ids) != 1 or
                                      not isinstance(issue_ids[0], str)):
            raise ValueError('invalid_issue_ids: select exactly one issue')
        if run_ref is not None and (not isinstance(run_ref, str) or not re.fullmatch(r'[0-9a-f]{24}', run_ref)):
            raise ValueError('invalid_task_ref: select the exact cause run reference')
        data, revision = self._read(project_id, version, attribution, ci_provenance=True)
        self._project(project_id)
        if snapshot_id is not None and snapshot_id != revision:
            raise ValueError('snapshot_changed: select from the current snapshot')
        envelope = self._envelope(data, revision, project_id, True)
        base = {'schema': 'cause/v1', 'project': project_id, 'snapshot': revision,
                'freshness': envelope.get('freshness', 'unknown'), 'as_of': envelope.get('generated_at') or 'unknown'}
        if 'version_scope' in envelope:
            base['version_scope'] = envelope['version_scope']
        if run_ref is not None:
            try:
                run_ref = self._canonical_task_ref(data, project_id, run_ref)
            except ValueError:
                return {**base, 'status': 'gap', 'gap': 'ambiguous_run_ref', 'verification': 'not_assessed',
                        'next': 'Select the exact run from observability_tasks.'}
        all_findings = [f for f in data['findings'] if self._matches(f, project_id)]
        findings = [f for f in data['_ci_rows'] if isinstance(f, dict) and self._matches(f, project_id)]
        legacy_issue = None
        if issue_ids is not None:
            requested = issue_ids[0]
            exact = [f for f in findings if f.get('finding_key') == requested]
            if not exact:
                exact = [f for f in findings if requested in f.get('ci_legacy_issue_ids', [])]
                legacy_issue = requested
            findings = exact
            if not findings:
                if any(f.get('finding_key') == requested for f in all_findings):
                    return {**base, 'status': 'gap', 'gap': 'collector_provenance_missing',
                            'verification': 'not_assessed', 'next': 'Use prepared collector CI evidence.'}
                raise ValueError('issue_not_in_project: select a project issue')
        candidates = []
        relevant_conflict = False
        for finding in findings:
            if issue_ids is None and run_ref is None and finding.get('status') != 'active':
                continue
            for receipt in finding.get('ci_evidence', []):
                if not isinstance(receipt, dict):
                    continue
                if legacy_issue and receipt.get('legacy_issue') != legacy_issue:
                    continue
                identity = receipt.get('identity')
                key = ci_evidence.identity_key(identity)
                proof = receipt.get('proof')
                ref = receipt.get('run_ref')
                if (not key or key[:2] != (project_id, finding.get('source')) or
                        ci_evidence.run_ref(identity) != ref or (run_ref is not None and ref != run_ref) or
                        not isinstance(proof, dict) or not isinstance(proof.get('fingerprint'), str) or
                        not re.fullmatch(r'[0-9a-f]{64}', proof['fingerprint'])):
                    continue
                if finding['finding_key'] in data['_ci_conflicts']:
                    relevant_conflict = True
                    continue
                candidates.append((finding, receipt))
        if relevant_conflict:
            return {**base, 'status': 'gap', 'gap': 'conflicting_collector_provenance',
                    'verification': 'not_assessed', 'next': 'Inspect the originating collector receipt.'}
        if not candidates:
            detail = findings[0].get('ci_evidence_gap') if issue_ids and len(findings) == 1 else None
            gap = detail if detail in ('missing_or_invalid_identity', 'conflicting_identity',
                                      'conflicting_run_receipts', 'conflicting_summary_log', 'conflicting_phase_receipts', 'unproven_job_boundary',
                                      'exact_assertion_unavailable') else 'exact_ci_evidence_unavailable'
            coverage_gaps = envelope.get('coverage_gaps', [])
            coverage_gap = next((item for item in coverage_gaps if isinstance(item, dict)), None)
            return {**base, 'status': 'gap', 'gap': gap,
                    **({'coverage_gap': coverage_gap} if coverage_gap else {}),
                    'verification': 'not_assessed', 'next': 'Inspect the originating check; old snapshots lack exact evidence.'}
        if run_ref is not None or legacy_issue is not None:
            identities = {ci_evidence.identity_key(r['identity']) for _, r in candidates}
            choices = {(f.get('finding_key'), r['proof'].get('test'), r['proof'].get('phase')) for f, r in candidates}
            if len(identities) != 1 or len(choices) != 1:
                return {**base, 'status': 'gap', 'gap': 'ambiguous_run', 'choices': len(choices),
                        'verification': 'not_assessed', 'next': 'Select one exact issue from diagnosis.'}
        finding, receipt = max(candidates, key=lambda item: (item[1].get('event_at') or '',
                                                             item[0].get('finding_key') or ''))
        identity, proof = receipt['identity'], receipt['proof']
        unresolved = proof.get('unresolved_failures', 0)
        unresolved = unresolved if type(unresolved) is int and 0 < unresolved <= 10000 else 0
        if run_ref is not None and issue_ids is None and unresolved:
            return {**base, 'status': 'gap', 'gap': 'run_failure_coverage_incomplete',
                    'issue': finding['finding_key'], 'run_ref': receipt['run_ref'],
                    'known_tests': 1, 'unresolved_failures': unresolved, 'verification': 'not_assessed',
                    'next': 'Select the exact issue; other failed jobs or tests lack an exact assertion.'}

        def exact_text(value, limit):
            return value if isinstance(value, str) and len(value) <= limit and scrub(value, limit) == value else 'unknown'

        source = identity['source']
        source_detail = envelope.get('coverage_details', {}).get(source, {})
        source_status = exact_text(source_detail.get('status'), 40)
        source_reason = exact_text(source_detail.get('reason'), 100)
        result = {**base, 'status': 'observed', 'source': source, 'scope': 'origin_ci' if source.endswith(':origin-ci') else 'ci_checklog',
                  'source_state': source_status, 'source_reason': source_reason,
                  'issue': finding['finding_key'], 'issue_state': exact_text(finding.get('status'), 20),
                  'last_seen': self._safe_time(receipt.get('event_at')) or 'unknown',
                  'run': {'pr': identity['pr'], 'head': identity['head'], 'attempt': identity['attempt'],
                          'ref': receipt['run_ref']},
                  'test': exact_text(proof.get('test'), 256), 'file': exact_text(proof.get('location'), 512),
                  'phase': exact_text(proof.get('phase'), 256), 'fingerprint': proof['fingerprint'],
                  'expected': ci_evidence.scalar(proof.get('expected')), 'got': ci_evidence.scalar(proof.get('got')),
                  'assertions': proof.get('assertion_count') if type(proof.get('assertion_count')) is int and
                      1 <= proof['assertion_count'] <= 16 else 'unknown',
                  'evidence_ref': f'check.log:{proof["log_line"]}' if type(proof.get('log_line')) is int and proof['log_line'] > 0 else 'unknown',
                  'observed': exact_text(proof.get('observed'), 160),
                  'cause': 'not_proven', 'verification': 'not_assessed'}
        operands = proof.get('operands')
        if (result['expected'] == 'unknown' and result['got'] == 'unknown' and
                isinstance(operands, list) and len(operands) == 2 and
                all(ci_evidence.scalar(x) != 'unknown' for x in operands)):
            result['operands'] = [ci_evidence.scalar(x) for x in operands]
        if unresolved:
            result['unresolved_failures'] = unresolved
        # No executable command from a log. One static, known runner mapping.
        if result['phase'] == 'swift plugins/agent-computer-use/skills/macos-cua/service':
            result['verify'] = 'At exact disposable HEAD: swift test --package-path plugins/agent-computer-use/skills/macos-cua/service -q'
        else:
            result['verify'] = 'Inspect the originating check on the exact head.'
        return result

    def sessions(self, project_id, session_ref=None, include_diagnostics=False, cursor=None, limit=64,
                 summary_only=False, run_ref=None, version=None, attribution=None, include_coverage=False):
        """List recent opaque session references or inspect one bounded stage timeline."""
        if type(include_diagnostics) is not bool:
            raise ValueError('invalid_diagnostics: pass true or false')
        if type(summary_only) is not bool or (summary_only and (session_ref is None or cursor is not None)):
            raise ValueError('invalid_session_ref: summary requires a session_ref and no cursor')
        data, revision = self._read(project_id, version, attribution)
        self._project(project_id)
        if session_ref is not None and not safe_session_ref(session_ref):
            raise ValueError('invalid_session_ref: select a reference returned by observability_sessions')
        if run_ref is not None and (session_ref is None or not isinstance(run_ref, str) or not re.fullmatch(r'[0-9a-f]{24}', run_ref)):
            raise ValueError('invalid_session_ref: select a run_ref from the session timeline')
        scope_detail = data.get('_selected_scope')
        entries = scope_detail.get('sessions', scope_detail.get('session_timelines', [])) if isinstance(scope_detail, dict) else data.get('session_index', data.get('session_timelines', []))
        entries = entries if isinstance(entries, list) else []
        rows = [r for r in entries[:50] if isinstance(r, dict) and safe_session_ref(r.get('session_ref'))
                and self._matches({'owner_ref': 'owner:' + str(r.get('project', '')),
                                   'latest_evidence': {'project': r.get('project')}}, project_id)]
        if session_ref is None:
            return {**self._envelope(data, revision, project_id, include_coverage), 'sessions': [
                {'session_ref': r['session_ref'], 'last_seen': self._safe_time(r.get('last_seen')) or 'unknown',
                 'total': r.get('total') if type(r.get('total')) is int and r['total'] >= 0 else None,
                 'truncated': r.get('truncated') is True} for r in rows]}
        row = next((r for r in rows if r['session_ref'] == session_ref), None)
        if row is None:
            raise ValueError('session_not_in_project: select a reference returned by observability_sessions')
        if isinstance(row.get('file'), str):
            try:
                detail = self._load_sidecar(data, row['file'])
            except ValueError:
                return {'snapshot_id': data.get('snapshot_id'),
                        'gap': {'code': 'snapshot_changed', 'next_action': 'Restart observability_sessions from the session list.'}}
            loaded = detail.get('session')
            if not isinstance(loaded, dict):
                return {'snapshot_id': data.get('snapshot_id'),
                        'gap': {'code': 'snapshot_changed', 'next_action': 'Restart observability_sessions from the session list.'}}
            if isinstance(scope_detail, dict):
                selected_version = data.get('version_scope', {}).get('version')
                selected_attr = data.get('version_scope', {}).get('attribution')
                events = []
                for event in loaded.get('events', []):
                    if not isinstance(event, dict):
                        continue
                    event_version = event.get('version')
                    event_attr = event.get('version_attribution')
                    if (not isinstance(event_version, str) or not event_version
                            or event_attr not in ('event', 'session_inferred')
                            or redact(event_version, 40) != event_version):
                        event_version, event_attr = None, 'unknown'
                    if (event_version, event_attr) == (selected_version, selected_attr):
                        events.append(event)
                row = {**loaded, **row, 'events': events}
            else:
                row = loaded
        stages = {'mic_preflight', 'audio_ready', 'realtime_ws_open', 'realtime_ready', 'stack_begin',
                  'response_done', 'ledger_task', 'task_outcome', 'comet_begin', 'comet_act', 'comet_end',
                  'cua_act', 'cua_state', 'voice_latency', 'usage', 'island_layout',
                  'user_request', 'model_response_start', 'model_response_end', 'assistant_reply',
                  'live_backend_input_queued',
                  'tool_start', 'tool_result', 'tool_error', 'tool_call_mirror',
                  'ledger_select', 'ledger_save_receipt', 'ledger_supersede'}
        metrics = {'speech_to_playback_ms', 'latency_ms', 'duration_ms', 'took_ms', 'backend_ms', 'duration_s', 'step_ms'}
        timeline = []
        for event in row.get('events', []) if isinstance(row.get('events'), list) else []:
            if not isinstance(event, dict) or event.get('stage') not in stages:
                continue
            duration = event.get('duration_ms')
            item = {'timestamp': self._safe_time(event.get('timestamp')) or 'unknown',
                             'stage': event['stage'], 'duration_ms': duration if type(duration) in (int, float) and 0 <= duration <= 86400000 else None,
                             'metric': event.get('metric') if event.get('metric') in metrics else None,
                             'outcome': event.get('outcome') if event.get('outcome') in ('success', 'failure', 'unknown') else 'unknown',
                             'build': (event['build'][:40] if isinstance(event.get('build'), str)
                                       and re.fullmatch(r'[A-Za-z0-9_.+\-]{1,40}', event['build']) else 'unknown'),
                             'version': redact(str(event['version']), 40) if event.get('version') else 'unknown',
                             'version_attribution': event.get('version_attribution') if event.get('version_attribution') in ('event', 'session_inferred', 'unknown') else 'unknown'}
            if isinstance(event.get('error_type'), str):
                item['error_type'] = redact(event['error_type'], 120)
            for key in ('input_tokens', 'output_tokens', 'total_tokens'):
                value = event.get(key)
                if type(value) is int and 0 <= value <= 2**53 - 1:
                    item[key] = value
            if event['stage'] in ('ledger_select', 'ledger_save_receipt', 'ledger_supersede'):
                if isinstance(event.get('ledger_rule'), str):
                    item['ledger_rule'] = event['ledger_rule'][:64]
                if type(event.get('ledger_selected_count')) is int and 0 <= event['ledger_selected_count'] <= 3:
                    item['ledger_selected_count'] = event['ledger_selected_count']
                for key in ('ledger_selected_id', 'ledger_supersedes', 'ledger_decision_id'):
                    if isinstance(event.get(key), str) and re.fullmatch(r'[0-9a-f]{24}', event[key]):
                        item[key] = event[key]
                if type(event.get('ledger_revision')) is int and 0 <= event['ledger_revision'] <= 100000:
                    item['ledger_revision'] = event['ledger_revision']
            if event['stage'] == 'ledger_task':
                if event.get('ledger_operation') in ('lookup', 'capture', 'recall', 'preference', 'unknown'):
                    item['ledger_operation'] = event['ledger_operation']
                if event.get('ledger_scope_kind') in ('missing', 'fleet', 'browser', 'tool', 'project', 'invalid'):
                    item['ledger_scope_kind'] = event['ledger_scope_kind']
                if type(event.get('ledger_rule_supplied')) is bool:
                    item['ledger_rule_supplied'] = event['ledger_rule_supplied']
                if event.get('ledger_error_category') in ('invalid_argument', 'invalid_query_terms', 'unavailable', 'outcome_unknown', 'other'):
                    item['ledger_error_category'] = event['ledger_error_category']
                if isinstance(event.get('ledger_result_status'), str):
                    item['ledger_result_status'] = redact(event['ledger_result_status'], 32)
                if type(event.get('ledger_decision_count')) is int and 0 <= event['ledger_decision_count'] <= 3:
                    item['ledger_decision_count'] = event['ledger_decision_count']
                if type(event.get('ledger_detail_truncated')) is bool:
                    item['ledger_detail_truncated'] = event['ledger_detail_truncated']
            if event['stage'] in ('mic_preflight', 'audio_ready'):
                for key, allowed in (('input_availability', ('available','unavailable','unknown')),
                                     ('input_recovery', ('recovered','not_observed','unknown'))):
                    if event.get(key) in allowed:
                        item[key] = event[key]
                if isinstance(event.get('input_device'), str):
                    item['input_device'] = redact(event['input_device'], 120)
                if type(event.get('input_rate')) in (int, float) and 0 < event['input_rate'] <= 768000:
                    item['input_rate'] = event['input_rate']
                if event.get('input_selection') == 'system_default_snapshot':
                    item['input_selection'] = event['input_selection']
            if event['stage'] == 'island_layout' and isinstance(event.get('layout'), dict):
                layout = event['layout']
                screen = layout.get('screen')
                island = layout.get('island')
                if isinstance(screen, dict) and isinstance(island, dict):
                    def relative(rect):
                        return {**rect, 'x': rect['x'] - screen['x'], 'y': rect['y'] - screen['y']}
                    item['layout'] = {key: layout[key] for key in ('trigger', 'transition_ref', 'transition_phase', 'transition_trigger') if key in layout}
                    item['layout'].update({'screen': {'w': screen['w'], 'h': screen['h']}, 'island': relative(island),
                                           'overlays': [relative(rect) for rect in layout.get('overlays', [])]})
            if event['stage'] == 'task_outcome':
                if event.get('task_outcome') in ('verified_success', 'verified_incomplete', 'unverified', 'cancelled'):
                    item['task_outcome'] = event['task_outcome']
                    item['task_outcome_attribution'] = 'caller_reported'
                if isinstance(event.get('task_check_id'), str) and re.fullmatch(r'[a-z][a-z0-9]*(?:_[a-z0-9]+)*', event['task_check_id']):
                    item['task_check_id'] = event['task_check_id'][:48]
                if event.get('task_evidence_class') in ('app_readback', 'browser_inventory', 'local_login', 'combined', 'tool_reported'):
                    item['task_evidence_class'] = event['task_evidence_class']
                tools = event.get('task_tools')
                if isinstance(tools, list):
                    item['task_tools'] = sorted({tool for tool in tools if isinstance(tool, str) and tool in ('cua_act', 'comet_act', 'system_volume')})
            for key in ('call_ref', 'response_ref', 'run_ref'):
                if isinstance(event.get(key), str) and re.fullmatch(r'[0-9a-f]{24}', event[key]):
                    item[key] = event[key]
            details = {key: scrub_detail(event.get(key)) for key in ('error_details', 'ledger_result_detail')
                       if isinstance(event.get(key), str) and event.get(key)}
            mirrors = event.get('mirrors')
            if isinstance(mirrors, list) and mirrors:
                item['mirrored_occurrences'] = len(mirrors)
                if include_diagnostics:
                    details['mirrors'] = [{'timestamp': self._safe_time(m.get('timestamp')) or 'unknown',
                                           'source': redact(str(m.get('source', '')), 120),
                                           'ref': redact(str(m.get('ref', '')), 160)}
                                          for m in mirrors[:20] if isinstance(m, dict)]
            item['diagnostics_available'] = bool(details)
            if include_diagnostics and details:
                item['diagnostics'] = details
            timeline.append(item)
        if run_ref is not None:
            timeline = [event for event in timeline if event.get('run_ref') == run_ref]
            if not timeline:
                raise ValueError('invalid_session_ref: select a run_ref from this session timeline')
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('invalid_limit: use an integer 1–100')
        if summary_only:
            native = [event for event in timeline if event['stage'] == 'cua_act']
            ledger_stages = ('ledger_select', 'ledger_save_receipt', 'ledger_supersede')
            ledger_trail = [event for event in timeline if event['stage'] in ledger_stages]
            builds = sorted({event['build'] for event in timeline if event.get('build') not in (None, '', 'unknown')})
            summary = {'events_by_stage': dict(Counter(event['stage'] for event in timeline)),
                       'failure_events_by_stage': dict(Counter(event['stage'] for event in timeline if event['outcome'] == 'failure')),
                       'native_event_outcomes': dict(Counter(event['outcome'] for event in native)),
                       'ledger_result_events': dict(Counter(event['ledger_result_status'] for event in timeline if 'ledger_result_status' in event)),
                       'task_outcome_events': dict(Counter(event['task_outcome'] for event in timeline if 'task_outcome' in event)),
                       'outcome_limitation': 'Recorded task outcomes, including legacy verified_success, are caller-reported and do not establish independent success.',
                       'versions': sorted({(event['version'], event['version_attribution']) for event in timeline}),
                       'builds': builds,
                       'build_attribution': 'event' if builds else 'unknown',
                       'ledger_trail_counts': {stage: sum(1 for event in ledger_trail if event['stage'] == stage)
                                               for stage in ledger_stages},
                       'ledger_trail': [{key: value for key, value in event.items()
                                         if key in ('stage', 'timestamp', 'ledger_rule', 'ledger_selected_count',
                                                    'ledger_selected_id', 'ledger_decision_id', 'ledger_revision',
                                                    'ledger_supersedes')} for event in ledger_trail[:50]],
                       'ledger_trail_truncated': len(ledger_trail) > 50,
                       'evidence_completeness': {
                           'event_count': len(timeline),
                           'events_with_duration': sum(event['duration_ms'] is not None for event in timeline),
                           'outcomes': dict(Counter(event['outcome'] for event in timeline)),
                           'stages_observed': sorted({event['stage'] for event in timeline}),
                           'diagnostics_included': include_diagnostics,
                           'timeline_truncated': row.get('truncated') is True,
                           'source_coverage': 'collected_events_only'}}
            failures = [event for event in timeline if event['outcome'] == 'failure']
            summary['first_failure'] = ({'stage': failures[0]['stage'], 'timestamp': failures[0]['timestamp']}
                                        if failures else None)
            if run_ref is not None:
                timed = [event for event in timeline if event['duration_ms'] is not None]
                summary['timed_stages'] = [{'stage': e['stage'], 'timestamp': e['timestamp'],
                                            'duration_ms': e['duration_ms'], 'metric': e['metric']} for e in timed[:100]]
                summary['timed_stages_truncated'] = len(timed) > 100
                summary['independent_task_result'] = 'unknown'
                summary['linkage'] = 'explicit_run_ref_only'
                known = [event['timestamp'] for event in timeline
                         if event['timestamp'] != 'unknown' and self._safe_time(event['timestamp'])]
                span = None
                if len(known) >= 2:
                    try:
                        start = datetime.fromisoformat(known[0].replace('Z', '+00:00'))
                        end = datetime.fromisoformat(known[-1].replace('Z', '+00:00'))
                        span = max(0, int((end - start).total_seconds() * 1000))
                    except ValueError:
                        span = None
                summary['task_identity'] = {'session_ref': session_ref, 'run_ref': run_ref,
                                            'builds': builds, 'build_attribution': 'event' if builds else 'unknown',
                                            'started_at': known[0] if known else 'unknown',
                                            'ended_at': known[-1] if known else 'unknown',
                                            'duration_ms': span}
                summary['evidence_completeness']['independent_task_result'] = 'unknown'
            envelope = self._envelope(data, revision, project_id, include_coverage)
            header = {key: envelope[key] for key in ('schema_version', 'project_id', 'snapshot_id', 'generated_at', 'freshness')}
            header['coverage'] = envelope.get('coverage', 'gaps: coverage unavailable')
            if include_coverage:
                header.update({key: envelope[key] for key in ('coverage_details', 'coverage_gaps',
                                                               'coverage_gap_scope', 'sources') if key in envelope})
            return {**header, 'session_ref': session_ref, **({'run_ref': run_ref} if run_ref else {}), 'summary': summary, 'total': len(timeline) if run_ref else row.get('total'),
                    'truncated': row.get('truncated') is True,
                    **({'limits': ['Session timeline was truncated.']} if row.get('truncated') is True else {})}
        page, next_cursor = self._page(timeline, cursor, revision, f'sessions:{project_id}:{session_ref}:{include_diagnostics}:{run_ref}', limit)
        return {**self._envelope(data, revision, project_id, include_coverage), 'session_ref': session_ref, **({'run_ref': run_ref} if run_ref else {}), 'timeline': page,
                'total': len(timeline) if run_ref else row.get('total'), 'truncated': row.get('truncated') is True, 'next_cursor': next_cursor}

    def tasks(self, project_id, status='all', cursor=None, limit=20):
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError('invalid_limit: pass an integer 1–100')
        if status not in ('all', 'success', 'failure', 'cancelled', 'unknown'):
            raise ValueError('invalid_task_status: use all, success, failure, cancelled or unknown')
        data, revision = self._read(project_id)
        self._project(project_id)
        snapshot_id = data.get('snapshot_id') or revision
        rows = [row for row in data.get('task_index', []) if isinstance(row, dict)
                and row.get('project') == project_id
                and (status == 'all' or row.get('outcome') == status)]
        offset, error = self._task_cursor(cursor, snapshot_id, project_id, None, None, f'tasks:{status}', len(rows))
        if error:
            return self._task_gap(error, snapshot_id)
        end = min(offset + limit, len(rows))
        page = rows[offset:end]
        next_cursor = (self._task_next_cursor(snapshot_id, project_id, None, None, f'tasks:{status}', end)
                       if end < len(rows) else None)
        gaps = [gap for gap in data.get('task_gaps', []) if isinstance(gap, dict)
                and gap.get('project') == project_id]
        if not data.get('task_index') and not gaps:
            gaps = [{'code': 'legacy_event_unlinked', 'producer': 'unknown', 'count': 0,
                     'next_action': 'Collect a snapshot with explicit run_id and step_ref fields.'}]
        return {**self._envelope(data, revision, project_id), 'tasks': [
            {key: value for key, value in row.items() if key in ('run_ref', 'request', 'outcome',
             'first_error_type', 'duration_ms', 'step_count', 'last_seen')} for row in page],
            'total': len(rows), 'next_cursor': next_cursor, 'gaps': gaps}

    @staticmethod
    def _as_run_ref(value):
        if not isinstance(value, str) or not 0 < len(value) <= 512:
            return None
        if re.fullmatch(r'[0-9a-f]{24}', value):
            return value
        return hashlib.sha256(value.encode()).hexdigest()[:24]

    @staticmethod
    def _canonical_task_ref(data, project_id, run_ref):
        rows = [row for row in data.get('task_index', []) if isinstance(row, dict) and row.get('project') == project_id]
        matches = set()
        for row in rows:
            identity = row.get('ci_identity')
            if identity is not None:
                key = ci_evidence.identity_key(identity)
                if (not key or key[0] != project_id or ci_evidence.run_ref(identity) != row.get('run_ref')):
                    continue
                if identity.get('legacy_ref') == run_ref or row.get('run_ref') == run_ref:
                    matches.add(row['run_ref'])
            elif row.get('run_ref') == run_ref:
                matches.add(run_ref)
        if len(matches) > 1:
            raise ValueError('ambiguous_run_ref')
        return next(iter(matches)) if matches else run_ref

    def _task_detail(self, data, project_id, run_ref):
        run_ref = self._as_run_ref(run_ref)
        if run_ref is None:
            raise ValueError('invalid_task_ref: pass a 24-character run_ref from observability_tasks, or the raw run_id from the log')
        row = next((row for row in data.get('task_index', []) if isinstance(row, dict)
                    and row.get('project') == project_id and row.get('run_ref') == run_ref), None)
        if row is None:
            return None
        if not isinstance(row.get('file'), str):
            return None
        detail = self._load_sidecar(data, row['file'])
        if detail.get('project') != project_id or detail.get('run_ref') != run_ref:
            raise ValueError('snapshot_changed: task sidecar identity differs from its index')
        return detail

    @staticmethod
    def _task_failure_view(task):
        failure = task.get('first_failure')
        if not isinstance(failure, dict):
            return None
        data = failure.get('data') if isinstance(failure.get('data'), dict) else {}
        fields = ('arguments', 'typed_text', 'query_terms', 'invalid_query_terms', 'selected_id', 'url', 'target',
                  'expected_target', 'found_target', 'match_count', 'near_miss_count', 'matching_targets',
                  'near_miss_targets', 'lease', 'cancel', 'cancel_ack', 'cancel_state', 'queued_action',
                  'queued_action_suppressed', 'target_run_ref', 'expected_outcome', 'hint', 'app')
        return {'step_ref': failure.get('step_ref'), 'stage': failure.get('stage'),
                'action': failure.get('action'), 'duration_ms': failure.get('duration_ms'),
                'error_type': failure.get('error_type') or 'unknown', 'message': failure.get('message'),
                **{key: data[key] for key in fields if key in data},
                **({'caused_by': failure['caused_by']} if failure.get('caused_by') else {}),
                **({'direct_inputs': task['direct_inputs']} if task.get('direct_inputs') else {})}

    @staticmethod
    def _task_step_view(step, first_failure=False):
        target = step.get('target') or step.get('data', {}).get('target') or '-'
        if isinstance(target, dict):
            target = target.get('name') or target.get('title') or target.get('role') or '-'
        duration = step.get('duration_ms')
        duration = f'{duration}ms' if isinstance(duration, (int, float)) and not isinstance(duration, bool) else '?ms'
        line = f"{step.get('stage') or 'step'} {step.get('action') or 'action'} {target} {duration}"
        if step.get('mirror_count', 1) > 1:
            line += f" x{step['mirror_count']}"
        if step.get('retry_of_step_ref'):
            line += f" retry_of={step['retry_of_step_ref']}"
        if first_failure:
            data = step.get('data') if isinstance(step.get('data'), dict) else {}
            fields = ('arguments', 'typed_text', 'query_terms', 'invalid_query_terms', 'selected_id', 'url', 'target',
                      'expected_target', 'found_target', 'match_count', 'near_miss_count', 'matching_targets',
                      'near_miss_targets', 'lease', 'cancel', 'cancel_ack', 'cancel_state', 'queued_action',
                      'queued_action_suppressed', 'target_run_ref', 'expected_outcome', 'hint', 'app')
            return {'step_ref': step.get('step_ref'), 'status': 'failure', 'line': line,
                    'error_type': step.get('error_type') or 'unknown',
                    **({'retry_of_run_ref': step['retry_of_run_ref']} if step.get('retry_of_run_ref') else {}),
                    'details': {key: data[key] for key in fields if key in data},
                    **({'mirror_refs': step['mirror_refs']} if step.get('mirror_refs') else {})}
        return {'step_ref': step.get('step_ref'), 'line': line,
                **({'retry_of_run_ref': step['retry_of_run_ref']} if step.get('retry_of_run_ref') else {}),
                **({'status': step['status']} if step.get('status', 'unknown') != 'success' else {}),
                **({'mirror_refs': step['mirror_refs']} if step.get('mirror_refs') else {})}

    def task(self, project_id, run_ref, cursor=None):
        data, revision = self._read(project_id)
        self._project(project_id)
        snapshot_id = data.get('snapshot_id') or revision
        run_ref = self._as_run_ref(run_ref)
        if run_ref is None:
            raise ValueError('invalid_task_ref: pass a 24-character run_ref from observability_tasks, or the raw run_id from the log')
        try:
            run_ref = self._canonical_task_ref(data, project_id, run_ref)
            task = self._task_detail(data, project_id, run_ref)
        except ValueError as error:
            return self._task_gap('ambiguous_run_ref' if str(error) == 'ambiguous_run_ref' else 'snapshot_changed',
                                  snapshot_id)
        if task is None:
            return self._task_gap('run_ref_missing', snapshot_id, run_ref=run_ref)
        steps = task.get('steps') if isinstance(task.get('steps'), list) else []
        offset, error = self._task_cursor(cursor, snapshot_id, project_id, run_ref, None, 'task', len(steps))
        if error:
            return self._task_gap(error, snapshot_id, run_ref=run_ref)
        observed = (task.get('outcome') or {}).get('observed', 'unknown')
        status = ('success' if observed in ('success', 'verified_success') else
                  'failure' if observed in ('failure', 'verified_incomplete') else
                  'cancelled' if observed == 'cancelled' else 'failure' if task.get('first_failure') else 'unknown')
        failure = self._task_failure_view(task)
        step_details = task.get('step_details') if isinstance(task.get('step_details'), dict) else {}

        def available_facets(page_steps):
            refs = {step.get('step_ref') for step in page_steps if isinstance(step, dict)}
            facet_steps = list(page_steps)
            failed_ref = failure.get('step_ref') if failure else None
            failed_step = next((step for step in steps if step.get('step_ref') == failed_ref), None)
            if failed_step and failed_ref not in refs:
                facet_steps.append(failed_step)
            return ';'.join(f"{step['step_ref']}:{facets}"
                            for step in facet_steps if isinstance(step, dict) and step.get('step_ref')
                            if (facets := self._task_facets(step_details.get(step['step_ref'], []))))
        header = {'status': status, 'snapshot_id': snapshot_id, 'project_id': project_id, 'run_ref': run_ref,
                  'request': task.get('request') if task.get('request') is not None else 'unknown',
                  'build': {'id': task.get('build') or 'unknown', 'version': task.get('version') or 'unknown',
                            'attribution': task.get('version_attribution') or 'unknown'},
                  'outcome': task.get('outcome') or {'expected': 'unknown', 'observed': 'unknown',
                                                      'next_action': 'Emit expected_outcome and task_outcome.'},
                  'first_failure': failure, 'ledger': task.get('ledger'), 'gaps': task.get('gaps', []),
                  **({'cancellation': task['cancellation']} if task.get('cancellation') else {}),
                  'total_steps': len(steps),
                  'generated_at': task.get('generated_at')}
        page, next_cursor = [], None
        for index in range(offset, len(steps)):
            step = steps[index]
            first = bool(failure and step.get('step_ref') == failure.get('step_ref'))
            item = self._task_step_view(step, first)
            candidate_end = index + 1
            candidate_cursor = (self._task_next_cursor(snapshot_id, project_id, run_ref, None, 'task', candidate_end)
                                if candidate_end < len(steps) else None)
            candidate_steps = page + [item]
            candidate = {**header, 'available_facets': available_facets(candidate_steps),
                         'steps': candidate_steps, 'next_cursor': candidate_cursor,
                         'truncated': candidate_cursor is not None,
                         **({'truncation_reason': 'page_byte_cap'} if candidate_cursor else {})}
            if len(json.dumps(candidate, ensure_ascii=False, separators=(',', ':')).encode()) > 4_096:
                if page:
                    next_cursor = self._task_next_cursor(snapshot_id, project_id, run_ref, None, 'task', index)
                    break
                item = {'step_ref': step.get('step_ref'), 'status': step.get('status', 'unknown'),
                        'line': (item.get('line') or '')[:160]}
                next_cursor = self._task_next_cursor(snapshot_id, project_id, run_ref, None, 'task', candidate_end) if candidate_end < len(steps) else None
                page.append(item)
                break
            page.append(item)
        end = offset + len(page)
        if next_cursor is None and end < len(steps):
            next_cursor = self._task_next_cursor(snapshot_id, project_id, run_ref, None, 'task', end)
        result = {**header, 'available_facets': available_facets(page), 'steps': page,
                  'next_cursor': next_cursor, 'truncated': next_cursor is not None,
                  **({'truncation_reason': 'page_byte_cap'} if next_cursor else {})}
        return result

    def task_detail(self, project_id, run_ref, step_ref, facet, cursor=None):
        data, revision = self._read(project_id)
        self._project(project_id)
        snapshot_id = data.get('snapshot_id') or revision
        run_ref = self._as_run_ref(run_ref)
        if run_ref is None:
            raise ValueError('invalid_task_ref: pass a 24-character run_ref from observability_tasks, or the raw run_id from the log')
        try:
            run_ref = self._canonical_task_ref(data, project_id, run_ref)
            task = self._task_detail(data, project_id, run_ref)
        except ValueError as error:
            return self._task_gap('ambiguous_run_ref' if str(error) == 'ambiguous_run_ref' else 'snapshot_changed',
                                  snapshot_id, run_ref=run_ref)
        if task is None:
            return self._task_gap('run_ref_missing', snapshot_id, run_ref=run_ref)
        if not isinstance(step_ref, str) or not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,128}', step_ref):
            return self._task_gap('step_ref_missing', snapshot_id, step_ref=step_ref)
        if facet not in ('arguments', 'error', 'observation', 'ledger_record', 'cancellation', 'lease', 'raw'):
            return self._task_gap('not_in_scope', snapshot_id, facet=facet)
        events = task.get('step_details', {}).get(step_ref, [])
        if not isinstance(events, list) or not events:
            return self._task_gap('step_ref_missing', snapshot_id, step_ref=step_ref)
        values = []
        for event in events:
            data_row = event.get('data') if isinstance(event.get('data'), dict) else {}
            if facet == 'arguments':
                value = data_row.get('arguments') or {key: data_row[key] for key in (
                    'request', 'typed_text', 'query_terms', 'invalid_query_terms', 'url', 'target') if key in data_row}
            elif facet == 'error':
                value = {key: event[key] for key in ('error_type', 'message') if event.get(key)}
            elif facet == 'observation':
                value = {key: data_row[key] for key in ('target', 'expected_target', 'found_target', 'match_count',
                         'near_miss_count', 'matching_targets', 'near_miss_targets', 'url') if key in data_row}
            elif facet == 'ledger_record':
                value = {**(event.get('ledger') or {}),
                         **{key: data_row[key] for key in ('query_terms', 'invalid_query_terms', 'selected_id') if key in data_row}}
            elif facet == 'cancellation':
                value = {key: data_row[key] for key in ('cancel', 'cancel_ack', 'cancel_state', 'target_run_ref',
                         'queued_action', 'queued_action_suppressed') if key in data_row}
            elif facet == 'lease':
                value = {'lease': data_row['lease']} if 'lease' in data_row else {}
            else:
                value = {key: event.get(key) for key in ('timestamp', 'stage', 'kind', 'duration_ms', 'status',
                         'error_type', 'message', 'data', 'retry_of_step_ref', 'retry_of_run_ref', 'mirror_of',
                         'caused_by', 'source') if event.get(key) is not None}
            if value:
                values.append(value)
        if not values:
            return self._task_gap('not_in_scope', snapshot_id, step_ref=step_ref, facet=facet)
        cap = 16_384 if facet == 'raw' else 4096
        offset, error = self._task_cursor(cursor, snapshot_id, project_id, run_ref, step_ref, facet, len(values))
        if error:
            return self._task_gap(error, snapshot_id, run_ref=run_ref, step_ref=step_ref, facet=facet)
        page, next_cursor = [], None
        for index in range(offset, len(values)):
            end = index + 1
            candidate_cursor = (self._task_next_cursor(snapshot_id, project_id, run_ref, step_ref, facet, end)
                                if end < len(values) else None)
            candidate = {'snapshot_id': snapshot_id, 'run_ref': run_ref, 'step_ref': step_ref, 'facet': facet,
                         'values': page + [values[index]], 'next_cursor': candidate_cursor,
                         'truncated': candidate_cursor is not None,
                         **({'truncation_reason': 'page_byte_cap'} if candidate_cursor else {})}
            if len(json.dumps(candidate, ensure_ascii=False, separators=(',', ':')).encode()) > cap:
                if page:
                    next_cursor = self._task_next_cursor(snapshot_id, project_id, run_ref, step_ref, facet, index)
                    break
                return {'snapshot_id': snapshot_id, 'run_ref': run_ref, 'step_ref': step_ref, 'facet': facet,
                        'values': [], 'truncated': True, 'truncation_reason': 'single_value_exceeds_page_cap',
                        'gap': {'code': 'facet_value_exceeds_page_cap',
                                'next_action': 'Request a smaller value from the producer.'},
                        'next_cursor': self._task_next_cursor(snapshot_id, project_id, run_ref, step_ref, facet, index)}
            page.append(values[index])
        end = offset + len(page)
        if next_cursor is None and end < len(values):
            next_cursor = self._task_next_cursor(snapshot_id, project_id, run_ref, step_ref, facet, end)
        return {'snapshot_id': snapshot_id, 'run_ref': run_ref, 'step_ref': step_ref, 'facet': facet,
                'values': page, 'truncated': next_cursor is not None, 'next_cursor': next_cursor,
                **({'truncation_reason': 'page_byte_cap'} if next_cursor else {})}

    def inspect(self, project_id, issue_id, cursor=None, limit=10, include_diagnostics=False, version=None, attribution=None,
                include_coverage=False):
        # Local edit (0.1.7): evidence pages are 1–10; validate before reading.
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 10:
            raise ValueError('invalid_limit: evidence pages are 1–10')
        if type(include_diagnostics) is not bool:
            raise ValueError('invalid_diagnostics: pass true or false')
        data, revision = self._read(project_id, version, attribution, ci_provenance=True)
        self._project(project_id)
        finding = next((f for f in data['findings'] if f['finding_key'] == issue_id and self._matches(f, project_id)), None)
        if finding is None:
            aliases = [f for f in data['_ci_rows'] if isinstance(f, dict) and self._matches(f, project_id)
                       and issue_id in f.get('ci_legacy_issue_ids', [])]
            receipts = [(f, r) for f in aliases for r in f.get('ci_evidence', [])
                        if isinstance(r, dict) and r.get('legacy_issue') == issue_id and
                        ci_evidence.identity_key(r.get('identity')) and
                        ci_evidence.run_ref(r['identity']) == r.get('run_ref')]
            choices = {(f['finding_key'], ci_evidence.identity_key(r['identity'])) for f, r in receipts}
            if len(choices) > 1 or any(f['finding_key'] in data['_ci_conflicts'] for f, _ in receipts):
                raise ValueError('ambiguous_issue_ref: select the replacement issue from current diagnosis')
            if len(choices) == 1:
                finding = receipts[0][0]
            else:
                raise ValueError('issue_not_in_project: use a full issue_id returned by observability_issues')
        events = finding.get('evidence_event_ids', [])
        page, next_cursor = self._page(events, cursor, revision, f'{project_id}:{issue_id}', limit)
        evidence = finding.get('latest_evidence', {})
        # Re-redact already bounded stored excerpts; never open their referenced files.
        excerpts = {key: redact(str(evidence[key]), 120) for key in
                    ('tool', 'program', 'error_type', 'exception_type', 'classification', 'exit_code',
                     'failing_test', 'command', 'first_error_line')
                    if evidence.get(key) is not None}
        raw_timeline = finding.get('event_timeline', [])
        timeline = []
        page_ids = set(page)
        safe_evidence_fields = ('tool', 'program', 'error_type', 'exception_type', 'classification', 'exit_code',
                                'failing_test', 'version', 'first_error_line',
                                'version_attribution', 'session_attribution',
                                'latest_attempt', 'samantha_label', 'app', 'ledger_operation', 'ledger_result_status',
                                'task_outcome', 'task_check_id', 'task_evidence_class', 'run_ref', 'response_ref')
        connection_fields = ('close_code', 'connected_s', 'stopping', 'reconnect_requested',
                             'close_frame_received', 'last_server_event_type', 'last_server_event_s',
                             'last_client_wire_type', 'last_client_wire_s', 'last_mic_append_s')
        if isinstance(raw_timeline, list):
            for item in raw_timeline[:64]:
                if (not isinstance(item, dict) or not isinstance(item.get('event_id'), str)
                        or item['event_id'] not in page_ids):
                    continue
                safe = item.get('safe_evidence', {})
                safe = safe if isinstance(safe, dict) else {}
                timeline_item = {
                    'event_ref': hashlib.sha256(item['event_id'].encode()).hexdigest()[:24],
                    'event_at': self._safe_time(item.get('event_at')) or 'unknown',
                    'received_at': self._safe_time(item.get('received_at')) or 'unknown',
                    'event_type': redact(str(item.get('event_type', 'unknown')), 40),
                    'outcome': item.get('outcome') if item.get('outcome') in ('failure', 'recovery') else 'unknown',
                    'evidence': {key: redact(str(safe[key]), 120) for key in safe_evidence_fields
                                 if safe.get(key) is not None},
                }
                if type(safe.get('ledger_decision_count')) is int and 0 <= safe['ledger_decision_count'] <= 3:
                    timeline_item['evidence']['ledger_decision_count'] = safe['ledger_decision_count']
                for key in ('input_tokens', 'output_tokens', 'total_tokens'):
                    value = safe.get(key)
                    if type(value) is int and 0 <= value <= 2**53 - 1:
                        timeline_item['evidence'][key] = value
                task_tools = safe.get('task_tools')
                if isinstance(task_tools, list):
                    timeline_item['evidence']['task_tools'] = sorted({tool for tool in task_tools if isinstance(tool, str) and tool in ('cua_act', 'comet_act', 'system_volume')})
                diagnostics = {key: scrub_detail(safe.get(key)) for key in ('error_details', 'ledger_result_detail')
                               if isinstance(safe.get(key), str) and safe.get(key)}
                timeline_item['diagnostics_available'] = bool(diagnostics)
                if include_diagnostics and diagnostics:
                    timeline_item['diagnostics'] = diagnostics
                if session_ref := safe_session_ref(safe.get('session_ref')):
                    timeline_item['evidence']['session_ref'] = session_ref
                for id_field, ref_field in (('attempt_id', 'attempt_ref'), ('invocation_id', 'invocation_ref')):
                    if isinstance(item.get(id_field), str):
                        timeline_item[ref_field] = hashlib.sha256(item[id_field].encode()).hexdigest()[:24]
                connection = safe.get('connection_diagnostics')
                if isinstance(connection, dict):
                    diagnostics = {}
                    for key in connection_fields:
                        value = connection.get(key)
                        if key.endswith('_type') and isinstance(value, str):
                            diagnostics[key] = redact(value, 80)
                        elif isinstance(value, bool):
                            diagnostics[key] = value
                        elif isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 86400:
                            diagnostics[key] = value
                    if diagnostics:
                        timeline_item['connection_diagnostics'] = diagnostics
                timeline.append(timeline_item)
        raw_failure_times = finding.get('failure_attempt_times', [])
        raw_recovery_times = finding.get('recovery_times', [])
        failure_times = self._safe_times(raw_failure_times)
        recovery_times = self._safe_times(raw_recovery_times)
        attempt_count = finding.get('failed_attempt_count', 0)
        recovery_count = finding.get('confirmed_recovery_count', 0)
        occurrences = {
            'failed_attempt_count': attempt_count if isinstance(attempt_count, int) and not isinstance(attempt_count, bool)
            and attempt_count >= 0 else 'unknown',
            'failure_attempt_times': failure_times,
            'failure_times_complete': (finding.get('failure_attempt_times_complete') is True and
                                       isinstance(raw_failure_times, list) and len(failure_times) == len(raw_failure_times)),
            'recovery_count': recovery_count if isinstance(recovery_count, int) and not isinstance(recovery_count, bool)
            and recovery_count >= 0 else 'unknown',
            'recovery_times': recovery_times,
            'recovery_times_complete': (finding.get('recovery_times_complete') is True and
                                        isinstance(raw_recovery_times, list) and len(recovery_times) == len(raw_recovery_times)),
            'count_scope': 'snapshot history; use UTC event times for a requested window',
        }
        summary = self._summary(finding)
        samantha_signals = None
        if finding.get('owner_ref') == 'owner:samantha':
            token_report = data.get('token_burn', {})
            agent = token_report.get('agents', {}).get('samantha', {}) if isinstance(token_report, dict) else {}
            signals = agent.get('signals', {}) if isinstance(agent, dict) else {}
            if isinstance(signals, dict):
                allowed = ('sessions', 'sessions_with_replies', 'responses', 'reconnects', 'reconnect_storm_sessions',
                           'truncations', 'realtime_errors', 'realtime_errors_recoverable', 'live_usage_rows',
                           'live_voice_sessions', 'live_voice_seconds', 'ws_closed', 'unexpected_ws_closed',
                           'tool_calls', 'tool_errors', 'tool_successes', 'tool_cancellations',
                           'tool_failure_rate', 'errors_per_session', 'task_outcomes')
                samantha_signals = {}
                for key in allowed:
                    value = signals.get(key)
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        samantha_signals[key] = value
                    elif key == 'task_outcomes' and isinstance(value, dict):
                        samantha_signals[key] = {name: count for name, count in value.items()
                                                 if name in ('verified_success', 'verified_incomplete', 'unverified', 'cancelled')
                                                 and isinstance(count, int) and not isinstance(count, bool) and count >= 0}
        timeline_total = finding.get('event_timeline_total', len(raw_timeline) if isinstance(raw_timeline, list) else 0)
        timeline_truncated = finding.get('event_timeline_truncated') is True
        if isinstance(timeline_total, bool) or not isinstance(timeline_total, int) or timeline_total < 0:
            timeline_total = len(timeline)
            timeline_truncated = True
        return {**self._envelope(data, revision, project_id, include_coverage), 'issue': summary,
                'owner': {key: summary[key] for key in
                          ('owner_ref', 'owner_revision', 'owner_locator', 'workflow_id', 'step_id')},
                'observed': redact(finding.get('what_happened'), 240),
                'suggested_investigation': redact(finding.get('fix'), 240),
                'recommendation_kind': 'rule_based_lead_not_proven_cause',
                'evidence': {'excerpts': excerpts, 'event_refs': [hashlib.sha256(str(x).encode()).hexdigest()[:24] for x in page],
                             'total_refs': len(events), 'excerpt_limit': 120,
                             'timeline': timeline, 'timeline_total': timeline_total,
                             'timeline_truncated': timeline_truncated, 'occurrences': occurrences,
                             'raw_logs_available': False}, 'next_cursor': next_cursor,
                'samantha_signals': samantha_signals,
                'checked_outcomes': {'confirmed_recovery_count': finding.get('confirmed_recovery_count', 0),
                                     'reported_recovery_count': finding.get('reported_recovery_count', 0),
                                     'fixed_at': finding.get('fixed_at'),
                                     'provenance': 'adapter-linked or operator-reported; not independently executed by MCP'},
                'acceptance_status': 'not_assessed'}

    # Local edit (0.1.19): bounded batch inspection for a shortlist from the brief.
    def inspect_many(self, project_id, issue_ids, limit=5, include_diagnostics=False, snapshot_id=None,
                     version=None, attribution=None, include_coverage=False):
        """Inspect 1–5 issue IDs in one call; a per-issue error does not fail the batch."""
        if not isinstance(issue_ids, list) or not 1 <= len(issue_ids) <= self.MAX_BATCH_ISSUES:
            raise ValueError(f'invalid_issue_ids: pass 1–{self.MAX_BATCH_ISSUES} issue IDs from observability_issues')
        seen, ordered = set(), []
        for issue_id in issue_ids:
            if not isinstance(issue_id, str) or not issue_id:
                raise ValueError('invalid_issue_ids: issue IDs must be strings from observability_issues')
            if issue_id not in seen:
                seen.add(issue_id)
                ordered.append(issue_id)
        _, revision = self._read(project_id, version, attribution)
        self._project(project_id)
        if snapshot_id is not None and snapshot_id != revision:
            raise ValueError('snapshot_changed: restart diagnosis')
        results, errors, envelope = [], [], None
        for issue_id in ordered:
            try:
                full = self.inspect(project_id, issue_id, limit=limit, include_diagnostics=include_diagnostics,
                                    version=version, attribution=attribution, include_coverage=include_coverage)
            except ValueError as error:
                code = str(error).split(':', 1)[0]
                if code not in ('issue_not_in_project', 'ambiguous_issue_ref'):
                    raise
                errors.append({'issue_id': issue_id, 'error': code})
                continue
            if full['snapshot_id'] != revision:
                raise ValueError('snapshot_changed: retry batch inspection')
            if envelope is None:
                envelope = {key: full[key] for key in self.ENVELOPE_FIELDS if key in full}
            results.append({key: value for key, value in full.items() if key not in self.ENVELOPE_FIELDS})
        if self._read(project_id, version, attribution)[1] != revision:
            raise ValueError('snapshot_changed: retry batch inspection')
        if envelope is None:
            raise ValueError(errors[0]['error'] if errors else 'issue_not_in_project')
        return {**envelope, 'issues': results, 'errors': errors, 'count': len(results)}

    def recommendation(self, project_id, operation='read'):
        self._read()
        scope = self._project(project_id)
        if scope.get('recommendation_target') != recommendations.TARGET:
            raise ValueError('unsupported_recommendation_scope: Decider recommendation pilot covers Context Ledger only; inspect issue for rule-based leads')
        if operation not in ('read', 'propose'):
            raise ValueError('invalid_operation')
        proposed = None
        if operation == 'propose':
            # Isolate CLI stdout from concurrent MCP requests; the owner supplies locking.
            completed = subprocess.run([sys.executable, '-m', 'backend.recommendations',
                                        '--state', str(self.runtime / 'recommendations.json'), 'propose'],
                                       cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                       env={**os.environ, 'OBSERVABILITY_DECIDER_SCRIPT': str(self.decider or ''),
                                            'OBSERVABILITY_DATA_DIR': str(self.runtime)},
                                       text=True, timeout=20)
            if completed.returncode:
                raise ValueError('recommendation_failed: check prepared evidence freshness and local Decider health')
            proposed = json.loads(completed.stdout)
        data, revision = self._read()
        rows = [proposed] if proposed else data.get('token_burn', {}).get('recommendations', [])
        result = []
        for record in rows:
            if record.get('target') != recommendations.TARGET:
                continue
            view = recommendations.presentation(record, data.get('token_burn', {}).get('evidence_packet', {}), time.time(),
                                                 retained=record.get('retained', True))
            result.append({k: view.get(k) for k in ('id', 'target', 'status', 'outcome', 'action', 'scope', 'completion_check',
                          'retained', 'evidence_changed', 'last_validated_at', 'expired', 'acceptance_status', 'actionable')})
            decision = record.get('decision', {})
            result[-1]['decision'] = {k: decision.get(k) for k in ('choice', 'confidence', 'margin', 'low_confidence', 'origin', 'ms')}
        return {**self._envelope(data, revision, project_id), 'recommendations': result,
                'proposal_requested': operation == 'propose',
                'note': 'Snapshot-backed view; a new explicit proposal appears after the next snapshot refresh.'}

    def decide(self, project_id, state, question, snapshot_id):
        data, revision = self._read()
        self._project(project_id)
        if revision != snapshot_id or self._envelope(data, revision)['freshness'] != 'fresh':
            raise ValueError('snapshot_changed_or_stale: fetch current project issues first')
        if not isinstance(state, str) or not 1 <= len(state) <= 4000:
            raise ValueError('invalid_state: 1–4000 characters required; no secrets')
        if (not isinstance(question, dict) or question.get('type') != 'choice' or
                not isinstance(question.get('criteria'), dict) or not 2 <= len(question['criteria']) <= 6):
            raise ValueError('invalid_question: choice with 2–6 criteria required')
        if len(json.dumps(question)) > 4000:
            raise ValueError('invalid_question: oversized')
        if not self.decider or not Path(self.decider).is_file():
            raise ValueError('decider_unavailable: optional local Decider not configured')
        spec = importlib.util.spec_from_file_location('observability_decider', self.decider)
        if spec is None or spec.loader is None:
            raise ValueError('decider_unavailable')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if (not isinstance(question.get('instructions'), str) or
                any(not isinstance(k, str) or not k.isidentifier() or len(k) > 40 or
                    not isinstance(v, str) or not 1 <= len(v) <= 500 for k, v in question['criteria'].items())):
            raise ValueError('invalid_question: labels must be short identifiers and descriptions bounded text')
        safe_question = {'type': 'choice', 'instructions': self._multiline(question['instructions'], 500),
                         'criteria': {k: self._multiline(v, 500) for k, v in question['criteria'].items()}}
        endpoint = urlsplit(module.DEFAULT_URL)
        if endpoint.scheme != 'http' or endpoint.hostname not in ('127.0.0.1', 'localhost', '::1'):
            raise ValueError('decider_unavailable: local loopback service required')
        questions = module.validate_questions({'decision': safe_question})
        started = time.monotonic()
        response = module.call(module.DEFAULT_URL, '/v1/decisions', {
            'model': module.DEFAULT_MODEL, 'state': self._multiline(state, 4000), 'questions': questions}, timeout=10)
        answer = module.summarize(response.get('answers'), 'decision', question['criteria'])
        return {**self._envelope(data, revision, project_id), 'decision': answer,
                'model': response.get('model', module.DEFAULT_MODEL), 'usage': response.get('usage'),
                'ms': round((time.monotonic() - started) * 1000),
                'limits': ['Choice confidence is not diagnosis confidence. No action was executed.']}
