# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""What stops working soon: TestFlight builds, App Store profiles and development copies on devices."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

TESTFLIGHT_DAYS = 90  # Apple expires every TestFlight build this long after its upload
WARN_DAYS = 14        # TestFlight and installed copies
PROFILE_DAYS = 30     # an App Store profile takes some work to renew
_uploads = {}


def moment(value):
    try:
        found = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def days_left(value, now=None):
    """Whole days until a time, negative once it passed, or None when unknown."""
    found = moment(value) if value else None
    return None if found is None else (found - (now or datetime.now(timezone.utc))) // timedelta(days=1)


def left_text(days):
    return ('expired' if days < 0 else 'expires today' if days == 0 else 'expires tomorrow' if days == 1 else
            f'expires in {days} days')


def testflight_upload(result_path):
    """When a saved run finished uploading to TestFlight, or ''."""
    path = Path(result_path)
    try:
        state = path.stat()
        key = (str(path), state.st_mtime_ns)
        if key not in _uploads:
            plan = json.loads((path.parent / 'plan.json').read_text(encoding='utf-8'))
            destinations = (plan.get('journey') or {}).get('destinations') or {}
            steps = set((destinations.get('testflight') or {}).get('steps') or ())
            rows = [row for row in json.loads(path.read_text(encoding='utf-8')).get('phases', [])
                    if row.get('id') in steps] if steps else []
            _uploads[key] = max((str(row.get('finished_at') or '') for row in rows), default='') if rows and all(
                row.get('status') == 'passed' for row in rows) else ''
        return _uploads[key]
    except (OSError, ValueError, AttributeError):
        return ''


def testflight_note(rows, now=None):
    """A warning when the project's newest TestFlight build expires soon; '' otherwise. ``rows`` are newest first."""
    now = now or datetime.now(timezone.utc)
    for row in rows:
        started = moment(row.get('started_at') or '')
        if started and now - started > timedelta(days=TESTFLIGHT_DAYS + 30):
            return ''  # long gone; nobody is testing it
        uploaded = moment(testflight_upload(row['path'])) if row.get('path') else None
        if uploaded:
            days = days_left(uploaded + timedelta(days=TESTFLIGHT_DAYS), now)
            return '' if days > WARN_DAYS else ('The newest TestFlight build ' + left_text(days)
                                                + '. Upload a new one to keep testers going.')
    return ''


def profile_notes(bundle_ids, profiles, now=None):
    """Warnings for App Store profiles about to expire, or expired this last month, with no newer one."""
    notes = []
    for bundle in sorted(bundle_ids):
        dated = [row for row in profiles if row.get('kind') == 'app-store' and row.get('expires')
                 and row['app_id'].partition('.')[2] == bundle]
        if dated:
            days = days_left(max((row['expires'] for row in dated), key=moment), now)
            if -PROFILE_DAYS <= days <= PROFILE_DAYS:
                notes.append('The App Store signing profile for ' + bundle + ' ' + left_text(days)
                             + '. Renew it before the next upload.')
    return notes


def project_notes(registry, histories):
    """{registration key: [warnings]} for the projects in ``histories`` ({key: saved runs, newest first})."""
    from .apple_signing import installed_profiles
    from .running_devices import bundle_owners
    owned = {}
    for bundle, key in bundle_owners(registry).items():
        owned.setdefault(key, set()).add(bundle)
    profiles = installed_profiles()
    return {key: [note for note in (testflight_note(rows or []), *profile_notes(owned.get(key, ()), profiles)) if note]
            for key, rows in histories.items()}


def installed_expiry(row):
    """When a development copy on an Apple device stops opening, as ISO text, or '' when unknown."""
    if row.get('expires'):
        return row['expires']
    if row['platform'] == 'android' or not row.get('sha256'):
        return ''
    from .latest_install import CannotInstall, find_package, package_facts
    paths = [row.get('package', '')] + [path for build in (row.get('delivered'), row.get('latest_build'))
                                       if build and build['sha256'] == row['sha256'] for path in build['paths']]
    try:
        return package_facts(find_package(dict(sha256=row['sha256'], paths=[path for path in paths if path]))).get('expires', '')
    except CannotInstall:
        return ''
