# Copyright (c) 2026 ispaure
# SPDX-License-Identifier: MIT

"""Small serializable contracts supplied by trusted local project adapters."""
from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
from .identifiers import IDENTIFIER
from .providers import TESTER_UPLOAD_PROVIDERS



def validate_expected_skips(patterns, skipped_tests='fail'):
    """Expected skip messages: up to 50 regular expressions, only where skips otherwise fail."""
    import re
    if not isinstance(patterns, (tuple, list)) or len(patterns) > 50 or any(
            not isinstance(value, str) or not value or len(value) > 500 for value in patterns):
        raise ValueError('Expected skips must be a list of up to 50 regular expressions.')
    if patterns and skipped_tests != 'fail':
        raise ValueError('Expected skips apply only when skipped tests fail the step.')
    for value in patterns:
        try:
            re.compile(value)
        except re.error as error:
            raise ValueError(f'Expected skip {value!r} is not a regular expression: {error}.') from None


def unexpected_skips(cases, patterns):
    """Skipped cases whose message (or, without one, ID) matches no expected pattern."""
    import re
    compiled = [re.compile(value) for value in patterns]
    return [case for case in cases if case['status'] == 'skipped' and not any(
        pattern.search(case.get('message') or f"{case.get('classname', '')}.{case.get('name', '')}")
        for pattern in compiled)]

@dataclass(frozen=True)
class Phase:
    """One executable step: an argv run in ``cwd`` with a timeout, after its ``dependencies``.

    ``kind``/``effect`` say what the step does (test, build, upload, ...), and
    ``artifacts`` are files it must produce. ``always`` steps (such as cleanup)
    run even when earlier steps fail. Adapters build phases; the Manager never
    invents them.
    """
    id: str
    argv: tuple[str, ...]
    cwd: str
    timeout: float = 600
    dependencies: tuple[str, ...] = ()
    environment: dict[str, str] = field(default_factory=dict)
    required: bool = True
    always: bool = False
    kind: str = 'test'
    artifacts: tuple[str, ...] = ()
    effect: str = 'inherit'
    resources: dict[str, int] = field(default_factory=dict)
    artifact_types: dict[str, str] = field(default_factory=dict)
    provider: str = ''
    stop_grace: float = 1
    waits_for: tuple[str, ...] = ()
    label: str = ''
    description: str = ''
    section: str = ''
    test_files: tuple[str, ...] = ()
    retry_exit_codes: tuple[int, ...] = ()
    retry_delay: float = 30
    not_performed_exit_codes: tuple[int, ...] = ()
    reuse_key: str = ''
    approval_required: bool = True
    reuse_probe: tuple[str, ...] = ()
    infrastructure_recovery: dict = field(default_factory=dict)
    # 'fail': a skipped JUnit case fails this step, so a delivery gate never passes with checks unrun.
    skipped_tests: str = 'allow'
    # With skipped_tests 'fail': regular expressions for skip messages that are expected here,
    # such as a test that needs a Git checkout or a private game copy. Any other skip still fails.
    expected_skips: tuple[str, ...] = ()
    # The host-wide work class it queues in (scheduler.CLASSES); '' infers one from argv,
    # 'none' never queues.
    work_class: str = ''

    def __post_init__(self):
        from .infrastructure_recovery import validate_policy
        validate_policy(self)
        if type(self.approval_required) is not bool or not self.approval_required and not (
                self.effect == 'deploy' or self.effect == 'upload' and self.provider in TESTER_UPLOAD_PROVIDERS
                or self.effect in {'upload', 'publish', 'dispatch'} and self.provider == 'github'):
            raise ValueError('Only explicit device deployment, tester upload or GitHub action may omit a separate approval.')
        if (not isinstance(self.reuse_probe, (list, tuple)) or
                any(not isinstance(arg, str) or not arg or '\x00' in arg for arg in self.reuse_probe)
                or self.reuse_probe and not self.reuse_key):
            raise ValueError('An evidence probe needs an explicit reuse key and structured arguments.')
        if (not isinstance(self.reuse_key, str) or self.reuse_key and
                (not re.fullmatch(r'[0-9a-f]{64}', self.reuse_key) or self.always
                 or self.effect != 'test' or self.kind != 'test')):
            raise ValueError('Only explicit test steps may declare an input-bound evidence reuse key.')
        if (not isinstance(self.retry_exit_codes, (tuple, list)) or
                any(type(code) is not int or not 1 <= code <= 255 for code in self.retry_exit_codes) or
                type(self.retry_delay) not in (int, float) or not .1 <= self.retry_delay <= 3600 or
                (self.retry_exit_codes and (self.effect != 'inspect' or self.always))):
            raise ValueError('Only inspection steps can retry declared temporary exit codes with a bounded delay.')
        if (not isinstance(self.not_performed_exit_codes, (tuple, list)) or
                any(type(code) is not int or not 1 <= code <= 255 for code in self.not_performed_exit_codes) or
                (self.not_performed_exit_codes and (self.effect != 'deploy' or self.kind != 'device'))):
            raise ValueError('Only device install steps can declare exit codes that prove nothing was installed.')
        if (not isinstance(self.test_files, (tuple, list)) or len(self.test_files) > 20000 or
                any(not isinstance(name, str) or not name or len(name) > 1000 for name in self.test_files)):
            raise ValueError('Test file inventory must contain bounded names declared by the project.')
        if not isinstance(self.waits_for, (tuple, list)) or any(not isinstance(name, str) or not name for name in self.waits_for):
            raise ValueError('Order prerequisites must be a list of step IDs.')
        if any(not isinstance(value, str) or len(value) > 2000 for value in (self.label, self.description)):
            raise ValueError('Step labels and descriptions must be bounded text.')
        if self.skipped_tests not in ('allow', 'fail'):
            raise ValueError('Skipped tests must be allow or fail.')
        validate_expected_skips(self.expected_skips, self.skipped_tests)
        from .scheduler import CLASSES
        if self.work_class not in ('', 'none', *CLASSES):
            raise ValueError('Step work class must be one of ' + ', '.join(CLASSES) + ', or none.')
        if self.section not in ('', 'source', 'platforms', 'delivery'):
            raise ValueError('Step section must be source, platforms or delivery.')
        from .providers import require_provider
        require_provider(self.provider)
        if self.effect not in {'inherit','inspect','test','build','maintain','deploy','upload','publish','dispatch'}:
            raise ValueError('Unsupported step effect.')
        if any(not isinstance(name,str) or not name or type(amount) is not int or amount<1 for name,amount in self.resources.items()):
            raise ValueError('Invalid step resources.')
        if (not IDENTIFIER.fullmatch(self.id) or not self.argv or not all(isinstance(v, str) and v for v in self.argv)
                or not self.cwd or not 0 < self.timeout <= 14400 or not 0 < self.stop_grace <= 300):
            raise ValueError('A phase needs a name, structured command, working directory and bounded timeout.')
        if any('\x00' in v for v in (*self.argv, self.cwd)):
            raise ValueError('Command arguments cannot contain NUL.')


@dataclass(frozen=True)
class Plan:
    """An ordered, reviewable set of phases for one project operation.

    A plan is prepared by the project adapter, saved as ``plan.json`` and
    identified by :attr:`identity`; execution and resume refuse a plan whose
    identity changed after review.
    """
    project: str
    operation: str
    source: dict
    phases: tuple[Phase, ...]
    workspace: str
    backend: str = 'local'
    effect: str = 'test'
    secret_environment: tuple[str, ...] = ('GH_TOKEN', 'GITHUB_TOKEN', 'FIREBASE_TOKEN')
    resource_locks: tuple[str, ...] = ()
    schema: int = 1
    max_workers: int = 1
    capacities: dict[str, int] = field(default_factory=dict)
    resources: dict[str, int] = field(default_factory=dict)
    settings: dict = field(default_factory=dict)
    adapter: dict = field(default_factory=dict)
    journey: dict = field(default_factory=dict)

    def __post_init__(self):
        if not all(isinstance(value,dict) for value in (self.source,self.settings,self.adapter,self.resources,self.capacities,self.journey)):
            raise ValueError('Source, settings, adapter and resource data must be objects.')
        if type(self.max_workers) is not int or not 1<=self.max_workers<=16:
            raise ValueError('Choose 1–16 bounded workers.')
        if self.schema != 1:
            raise ValueError('Unsupported plan schema; keep the original and migrate explicitly.')
        if not self.project or not self.phases or self.effect not in {'inspect', 'test', 'build', 'maintain', 'deploy', 'upload', 'publish', 'dispatch'}:
            raise ValueError('Invalid operation plan.')
        seen = set()
        recovery_resources = {}
        for phase in self.phases:
            if phase.infrastructure_recovery:
                policy = phase.infrastructure_recovery
                resource = policy['resource']
                if self.capacities.get(resource, 1) != 1:
                    raise ValueError('Infrastructure recovery requires an exclusive target resource.')
                target = (policy['environment'], policy['target'])
                if recovery_resources.setdefault(target, resource) != resource:
                    raise ValueError('All tests recovering the same target must share its resource lock.')
            if phase.id in seen or any(dependency not in seen for dependency in (*phase.dependencies, *phase.waits_for)):
                raise ValueError('Phase IDs must be unique and dependencies must precede their consumers.')
            if any(phase.environment.get(name) for name in self.secret_environment):
                raise ValueError('Secret environment values must be inherited, not serialized in a plan.')
            seen.add(phase.id)
        if self.journey:
            from .journeys import validate_plan
            validate_plan(self)

    def data(self):
        """Serializable plan data; optional fields are dropped so older plan hashes stay stable."""
        data = asdict(self)
        # Keep legacy plan hashes stable when scheduling-only edges are absent.
        for phase in data['phases']:
            if not phase['infrastructure_recovery']:
                phase.pop('infrastructure_recovery')
            if phase['approval_required']:
                phase.pop('approval_required')
            if not phase['reuse_probe']:
                phase.pop('reuse_probe')
            if not phase['retry_exit_codes']:
                phase.pop('retry_exit_codes')
                phase.pop('retry_delay')
            if not phase['not_performed_exit_codes']:
                phase.pop('not_performed_exit_codes')
            for key in ('label', 'description', 'section', 'test_files', 'reuse_key'):
                if not phase[key]:
                    phase.pop(key)
            if not phase['waits_for']:
                phase.pop('waits_for')
            if phase['skipped_tests'] == 'allow':
                phase.pop('skipped_tests')
            if not phase['expected_skips']:
                phase.pop('expected_skips')
            if not phase['work_class']:
                phase.pop('work_class')
        # Preserve pre-journey plan hashes so retained legacy runs still resume.
        if not self.journey:
            data.pop('journey')
        return data

    @property
    def identity(self):
        """SHA-256 of the canonical plan data: the digest users review and pass to ``run``."""
        return hashlib.sha256(json.dumps(self.data(), sort_keys=True).encode()).hexdigest()

    def save(self, path):
        """Write ``plan.json`` privately after rejecting secret values and inherited credentials."""
        from .credentials import reject_secrets
        data = self.data()  # Serialize once; large plans carry thousands of test files.
        reject_secrets(data)
        encoded = json.dumps(data, indent=2) + '\n'
        if any(os.environ.get(name) and os.environ[name] in encoded for name in self.secret_environment):
            raise ValueError('Plan data contains an inherited secret; use protected credential references.')
        from .profiles import save_json
        save_json(path, data)

    @classmethod
    def load(cls, path):
        # A plan is trusted executable configuration, like a local script.
        # Profiles and incoming documents never become plans automatically.
        return cls.from_data(json.loads(Path(path).read_text()))

    @classmethod
    def from_data(cls, data):
        try:
            if not isinstance(data,dict) or not isinstance(data.get('phases'),(list,tuple)):
                raise ValueError('Plan must be an object with structured phases.')
            data=dict(data)
            phases=[]
            for row in data['phases']:
                if not isinstance(row,dict) or not isinstance(row.get('argv'),(list,tuple)):
                    raise ValueError('Plan commands must be argument lists, never shell strings.')
                if not isinstance(row.get('waits_for', ()), (list, tuple)):
                    raise ValueError('Order prerequisites must be a list of step IDs.')
                if not isinstance(row.get('test_files', ()), (list, tuple)):
                    raise ValueError('Test file inventory must be a list of project-declared names.')
                phases.append(Phase(**dict(row,test_files=tuple(row.get('test_files', ())),expected_skips=tuple(row.get('expected_skips', ())),waits_for=tuple(row.get('waits_for', ())),argv=tuple(row['argv']),dependencies=tuple(row.get('dependencies',())))))
            data['phases']=tuple(phases)
            return cls(**data)
        except (TypeError,KeyError) as error:
            raise ValueError('Invalid or unsupported plan fields; preserve the original and inspect a new plan.') from error
