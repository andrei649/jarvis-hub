#!/usr/bin/env python3
"""Say which rules GitHub enforces on ``main``, and how they differ from ``selfdev-policy.json``.

GitHub keeps such rules in two places with separate addresses: rulesets, and the older branch protection.
This command reads both through the ``gh`` program and says which one each rule comes from. It only sends GET
requests, so it changes nothing.

What cannot be read is reported as unknown, never as "no rule". Only an administrator of the repository may read
branch protection.

    python scripts/check_repo_controls.py

Exit code 0: the rules and the policy were read, whatever they say. 1: a part of them is unknown.
"""

from __future__ import annotations

import argparse
import fnmatch
import itertools
import json
import re
import shutil
import subprocess  # nosec B404 - a fixed argv list for gh, never a shell
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.core.repository_address import REPOSITORY  # noqa: E402
from scripts import selfdev_policy  # noqa: E402

BRANCH = "main"
POLICY = ROOT / "selfdev-policy.json"
WORKFLOWS = ROOT / ".github" / "workflows"
TIMEOUT_SECONDS = 30
PAGE_SIZE = 100  # the most GitHub gives at once
MAX_PAGES = 20
GITHUB_ACTIONS_APP = 15368

RULESETS = "rulesets"
PROTECTION = "branch protection"
APPROVALS = "approvals required"
STALE = "old approval dropped after a push"
LAST_PUSH = "last push needs someone else's approval"
OWNERS = "a code owner must approve"
NAMED = "named reviewers must approve"
CHECKS = "required checks"
SETTINGS = (APPROVALS, STALE, LAST_PUSH, OWNERS, NAMED)

# Settings of a pull request rule that ask for nobody's approval.
NOT_AN_APPROVAL = {
    "allowed_merge_methods", "required_review_thread_resolution", "automatic_copilot_code_review_enabled",
    "dismissal_restriction", "dismissal_restrictions", "ignore_approvals_from_contributors",
    # GitHub adds one approval to the number asked, for a Copilot pull request with no person behind it, and turns
    # this on by itself. It documents that it does nothing while the number is 0.
    "require_extra_approval_for_unattributed_changes",
    # Who may skip the approval, in branch protection.
    "bypass_pull_request_allowances",
}
NOT_A_PART = {"url", "contexts_url", "enabled"}
# Rules that hold a merge until some result is in, without naming a check.
WAITS_FOR_A_RESULT = {"workflows", "code_scanning", "code_quality", "code_coverage", "secret_scanning",
                      "required_deployments", "license_compliance_scanning"}
# The other rules and settings that GitHub documents; none of them asks for an approval. A name that is in no list
# here is newer than this command, so nothing is promised about it.
NO_APPROVAL_RULES = WAITS_FOR_A_RESULT | {
    "creation", "update", "deletion", "non_fast_forward", "merge_queue", "required_linear_history",
    "required_signatures", "copilot_code_review", "commit_message_pattern", "commit_author_email_pattern",
    "committer_email_pattern", "branch_name_pattern", "tag_name_pattern", "file_path_restriction",
    "file_extension_restriction", "max_file_path_length", "max_file_size"}
NO_APPROVAL_PROTECTION = {
    "required_signatures", "required_linear_history", "required_conversation_resolution", "allow_force_pushes",
    "allow_deletions", "allow_fork_syncing", "block_creations", "lock_branch"}


@dataclass
class Found:
    """What the sources say. ``None`` as a value means: the source has the setting and it could not be read."""

    reads: list[tuple[str, str]] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)
    values: dict[str, list[tuple[str, Any]]] = field(default_factory=lambda: {name: [] for name in SETTINGS})
    checks: dict[str, list[tuple[str, int | None]]] = field(default_factory=dict)
    checks_unknown: list[str] = field(default_factory=list)
    methods: list[tuple[str, list[str] | None]] = field(default_factory=list)
    others: list[str] = field(default_factory=list)
    unfamiliar: list[str] = field(default_factory=list)
    waits: list[str] = field(default_factory=list)

    def cannot_read(self, source: str, reason: str) -> None:
        self.reads.append((source, f"UNKNOWN: {reason}"))
        self.unread.append(source)
        self.checks_unknown.append(source)
        for name in SETTINGS:
            self.values[name].append((source, None))

    @property
    def complete(self) -> bool:
        """Whether every rule and every setting of it was understood as an answer."""
        return not (self.unread or self.checks_unknown or self.unfamiliar or any(value is None for _, value in self.methods)
                    or any(value is None for given in self.values.values() for _, value in given))


def _plain(text: Any) -> str:
    """Text from outside, on one line and without control characters."""
    return "".join(char if char.isprintable() else "?" for char in str(text))


def _short(text: Any) -> str:
    line = _plain(" ".join(str(text).split()))
    return line if len(line) <= 300 else f"{line[:300]}..."


# ------------------------------------------------------------------ GitHub

def _get(address: str, **query: int) -> tuple[int | None, Any, str]:
    """One GET request: (HTTP status, parsed body, why it cannot be used). The reason is empty for a good answer."""
    program = shutil.which("gh")
    if program is None:
        return None, None, "the GitHub program gh is not installed (https://cli.github.com)"
    argv = [program, "api", "-i", "--hostname", "github.com", "--method", "GET", address]
    for name, value in query.items():
        argv += ["-F", f"{name}={value}"]
    try:
        done = subprocess.run(  # nosec B603 - resolved program, argv list, no shell
            argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        return None, None, f"GitHub did not answer in {TIMEOUT_SECONDS} seconds"
    except OSError as exc:
        return None, None, f"gh could not be started: {_short(exc)}"
    head, _, body = done.stdout.partition("\n\n")
    status_line = re.match(r"HTTP/[\d.]+ (\d{3})\b", head)
    if status_line is None:
        return None, None, f"gh gave no answer from GitHub: {_short(done.stderr) or 'it said nothing'}"
    status = int(status_line[1])
    try:
        parsed = json.loads(body)
    except (ValueError, RecursionError):
        return status, None, f"GitHub answered {status} with something that is not complete JSON"
    if status != 200:
        said = parsed.get("message") if isinstance(parsed, dict) else None
        return status, parsed, f"GitHub answered {status}: {_short(said or 'no reason given')}"
    return status, parsed, ""


def _bool(section: dict[str, Any], key: str) -> bool | None:
    value = section.get(key)
    return value if isinstance(value, bool) else None


def _count(section: dict[str, Any], key: str) -> int | None:
    value = section.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _is_on(value: Any) -> bool:
    """Whether an optional setting does something; GitHub writes off as false, 0, null, or an empty list."""
    if isinstance(value, dict):
        if isinstance(value.get("enabled"), bool):
            return value["enabled"]
        return any(_is_on(part) for name, part in value.items() if not name.endswith("url"))
    return bool(value)


def _add_checks(found: Found, source: str, listed: Any, app_key: str) -> None:
    if not isinstance(listed, list):
        found.checks_unknown.append(source)
        return
    for item in listed:
        name = item.get("context") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name:
            found.checks_unknown.append(source)
            continue
        app = item.get(app_key)
        found.checks.setdefault(name, []).append((source, app if isinstance(app, int) and app > 0 else None))


def _add_leftovers(found: Found, source: str, section: dict[str, Any], known: set[str]) -> None:
    """Name the settings that are on and that this report has no line for."""
    for key, value in section.items():
        if key in known or key in NOT_A_PART or not _is_on(value):
            continue
        found.others.append(f"{_plain(key)}  [{source}]")
        if key not in NOT_AN_APPROVAL:
            found.unfamiliar.append(_plain(key))


def _add_pull_request_rule(found: Found, source: str, rule: dict[str, Any]) -> None:
    given = rule.get("parameters")
    if not isinstance(given, dict):
        given = {}
    found.values[APPROVALS].append((source, _count(given, "required_approving_review_count")))
    found.values[STALE].append((source, _bool(given, "dismiss_stale_reviews_on_push")))
    found.values[LAST_PUSH].append((source, _bool(given, "require_last_push_approval")))
    found.values[OWNERS].append((source, _bool(given, "require_code_owner_review")))
    named = given.get("required_reviewers") or []
    readable = isinstance(named, list) and all(isinstance(item, dict) for item in named)
    # A minimum of 0 only asks these reviewers to look.
    found.values[NAMED].append(
        (source, any(item.get("minimum_approvals") != 0 for item in named) if readable else None))
    methods = given.get("allowed_merge_methods")
    if methods is not None:
        readable = isinstance(methods, list) and all(isinstance(method, str) for method in methods)
        found.methods.append((source, methods if readable else None))
    _add_leftovers(found, source, given, {
        "required_approving_review_count", "dismiss_stale_reviews_on_push", "require_last_push_approval",
        "require_code_owner_review", "required_reviewers", "allowed_merge_methods"})


def read_rulesets(found: Found) -> None:
    """The rules of every active ruleset that covers the branch, the organization's too."""
    rules: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        _status, body, problem = _get(f"repos/{REPOSITORY}/rules/branches/{BRANCH}", per_page=PAGE_SIZE, page=page)
        if not problem and not (isinstance(body, list) and all(
                isinstance(rule, dict) and isinstance(rule.get("type"), str) for rule in body)):
            problem = "GitHub's answer is not a list of rules"
        if problem:
            found.cannot_read(RULESETS, problem)
            return
        rules += body
        if len(body) < PAGE_SIZE:
            break
    else:
        found.cannot_read(RULESETS, f"more than {MAX_PAGES * PAGE_SIZE} rules")
        return
    sources = []
    for rule in rules:
        source = f"ruleset {_plain(rule.get('ruleset_id', 'without a number'))}"
        if rule.get("ruleset_source_type", "Repository") != "Repository":
            source += f" of {_plain(rule.get('ruleset_source'))}"
        if source not in sources:
            sources.append(source)
        if rule["type"] == "pull_request":
            _add_pull_request_rule(found, source, rule)
        elif rule["type"] == "required_status_checks":
            given = rule.get("parameters")
            given = given if isinstance(given, dict) else {}
            _add_checks(found, source, given.get("required_status_checks"), "integration_id")
            if _is_on(given.get("strict_required_status_checks_policy")):
                found.others.append(f"the branch must be up to date before a merge  [{source}]")
        else:
            found.others.append(f"{_plain(rule['type'])}  [{source}]")
            if rule["type"] in WAITS_FOR_A_RESULT:
                found.waits.append(rule["type"])
            if rule["type"] not in NO_APPROVAL_RULES:
                found.unfamiliar.append(_plain(rule["type"]))
    found.reads.append((RULESETS, f"read, {len(rules)} rule(s) in {', '.join(sources)}" if rules else "read, no rule"))


def read_protection(found: Found) -> None:
    """The older branch protection. GitHub shows it to an administrator only."""
    status, body, problem = _get(f"repos/{REPOSITORY}/branches/{BRANCH}/protection")
    said = body.get("message") if isinstance(body, dict) else None
    if status == 404 and said == "Branch not protected":
        found.reads.append((PROTECTION, "read, no rule"))
        return
    if not problem and not (isinstance(body, dict) and isinstance(body.get("enforce_admins"), dict)):
        problem = "GitHub's answer does not hold the settings of a protected branch"
    if problem:
        if status == 401 or str(said).startswith(("Not Found", "Must have admin rights", "Resource not accessible")):
            problem += (". GitHub shows branch protection to an administrator of the repository only: sign in as one "
                        "with gh auth login and run this again, or look under Settings, Branches")
        found.cannot_read(PROTECTION, problem)
        return
    found.reads.append((PROTECTION, "read, the branch is protected"))
    if not _is_on(body["enforce_admins"]):
        found.others.append(f"administrators may merge past it  [{PROTECTION}]")

    reviews = body.get("required_pull_request_reviews")
    if reviews is not None:
        given = reviews if isinstance(reviews, dict) else {}
        found.values[APPROVALS].append((PROTECTION, _count(given, "required_approving_review_count")))
        found.values[STALE].append((PROTECTION, _bool(given, "dismiss_stale_reviews")))
        found.values[LAST_PUSH].append((PROTECTION, _bool(given, "require_last_push_approval")))
        found.values[OWNERS].append((PROTECTION, _bool(given, "require_code_owner_reviews")))
        _add_leftovers(found, PROTECTION, given, {
            "required_approving_review_count", "dismiss_stale_reviews", "require_last_push_approval",
            "require_code_owner_reviews"})

    checks = body.get("required_status_checks")
    if checks is not None:
        given = checks if isinstance(checks, dict) else {}
        listed, names = given.get("checks"), given.get("contexts")
        # `contexts` is the older list of the same names; an answer may hold only that one.
        if isinstance(names, list):
            newer = listed if isinstance(listed, list) else []
            have = [item.get("context") for item in newer if isinstance(item, dict)]
            listed = newer + [{"context": name} for name in names if name not in have]
        _add_checks(found, PROTECTION, listed, "app_id")
        if _is_on(given.get("strict")):
            found.others.append(f"the branch must be up to date before a merge  [{PROTECTION}]")
    if body.get("restrictions") is not None:  # empty lists in it mean that nobody may push
        found.others.append(f"restrictions  [{PROTECTION}]")
    for key, value in body.items():
        if key not in {"restrictions", "enforce_admins", "required_pull_request_reviews", "required_status_checks",
                       "name", "protection_url"} | NOT_A_PART and _is_on(value):
            found.others.append(f"{_plain(key)}  [{PROTECTION}]")
            if key not in NO_APPROVAL_PROTECTION:
                found.unfamiliar.append(_plain(key))


# ------------------------------------------------------- who posts a check

EVERY = 3  # a pull request always gets this check
SOME = 2
NEVER = 1

SAYS = {
    EVERY: "every pull request reports it{why}",
    SOME: "a pull request may never report it ({why}), and then waits for it",
    NEVER: "no pull request starts it ({why}); a pull request waits for it",
}
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}")


@dataclass
class Workflows:
    """The check names that the workflows of this checkout post, and how a pull request reaches them."""

    posts: dict[str, tuple[int, str]] = field(default_factory=dict)
    computed: list[re.Pattern[str]] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)

    def verdict(self, name: str, apps: list[int | None]) -> str:
        if any(app not in (None, GITHUB_ACTIONS_APP) for app in apps):
            return "another app posts it, so the workflows cannot tell"
        if name in self.posts:
            reach, why = self.posts[name]
            return SAYS[reach].format(why=why)
        if any(pattern.fullmatch(name) for pattern in self.computed):
            return "cannot tell: a workflow makes up names like this one when it runs"
        if self.unreadable:
            return f"cannot tell: not readable here: {', '.join(self.unreadable)}"
        return ("no workflow in this checkout posts it; unless something outside the repository does, a pull request "
                "waits for it forever")


def _patterns_cover(patterns: Any) -> bool:
    """Whether the list names the branch; a later pattern wins, and one with ``!`` takes the branch out."""
    covered = False
    for pattern in map(str, patterns if isinstance(patterns, list) else [patterns]):
        if fnmatch.fnmatchcase(BRANCH, pattern.removeprefix("!")):
            covered = not pattern.startswith("!")
    return covered


def _reach(events: Any) -> tuple[int, str]:
    """How far the triggers of a workflow cover the pull requests to the branch."""
    if isinstance(events, str):
        events = [events]
    if not isinstance(events, dict):
        events = dict.fromkeys(events or [])
    best = (NEVER, f"its workflow runs on {', '.join(map(str, events)) or 'nothing'}")
    for event in ("pull_request", "pull_request_target"):
        if event not in events:
            continue
        given = events[event] or {}
        reach = (EVERY, "")
        if (not _patterns_cover(given.get("branches", BRANCH))
                or _patterns_cover(given.get("branches-ignore", []))):
            reach = (NEVER, f"its workflow leaves out pull requests to {BRANCH}")
        elif "paths" in given or "paths-ignore" in given:
            reach = (SOME, "its workflow looks at which files changed")
        elif "types" in given and not {"opened", "synchronize"} <= set(given["types"] or []):
            reach = (SOME, "its workflow does not start on every push to a pull request")
        best = max(best, reach)
    push = events.get("push") or {}
    everywhere = not ({"branches", "tags"} & set(push)) or set(push.get("branches") or []) - {BRANCH}
    if "push" in events and best[0] == NEVER and everywhere:
        best = (SOME, "its workflow runs on a push to a branch of this repository")
    return best


def _job_names(job_id: str, job: dict[str, Any]) -> tuple[list[str], re.Pattern[str] | None]:
    """The check names of one job, or the shape of them when they are only known at run time."""
    matrix = (job.get("strategy") or {}).get("matrix")
    title = str(job.get("name") or job_id)
    if "uses" in job:
        return [], re.compile(f"{_shape(title)} / .*")
    if matrix is None:
        return ([title], None) if not EXPRESSION.search(title) else ([], re.compile(_shape(title)))
    if not job.get("name"):
        title += f" ({', '.join(f'${{{{ matrix.{key} }}}}' for key in matrix)})" if isinstance(matrix, dict) else ""
    plain = isinstance(matrix, dict) and not {"include", "exclude"} & set(matrix) and all(
        isinstance(values, list) and not any(isinstance(value, (dict, list)) for value in values)
        for values in matrix.values())
    wanted = {part.strip().removeprefix("matrix.") for part in EXPRESSION.findall(title)}
    if not plain or not wanted <= set(matrix):
        named = bool(job.get("name"))
        return [], re.compile(_shape(title) if named else f"{re.escape(job_id)} \\(.*\\)")
    names = []
    for combination in itertools.product(*matrix.values()):
        values = dict(zip(matrix, combination, strict=True))
        names.append(EXPRESSION.sub(
            lambda part, values=values: str(values[part[1].strip().removeprefix("matrix.")]), title))
    return names, None


def _shape(title: str) -> str:
    """A pattern for a name with expressions in it."""
    return ".*".join(re.escape(part) for part in EXPRESSION.split(title)[::2])


def read_workflows() -> Workflows:
    """Read the check names from the workflow files of this checkout."""
    known = Workflows()
    try:
        import yaml
    except ImportError:
        known.unreadable.append("every workflow (PyYAML is not installed)")
        return known
    files = sorted(path for path in WORKFLOWS.glob("*") if path.suffix in (".yml", ".yaml"))
    if not files:
        known.unreadable.append("the workflow folder")
    for path in files:
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            # YAML reads the bare word `on` as true.
            reach = _reach(document["on"] if "on" in document else document[True])
            jobs = [(str(job_id), job or {}) for job_id, job in document["jobs"].items()]
            named = [(_job_names(job_id, job), job) for job_id, job in jobs]
        except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError):
            known.unreadable.append(path.name)
            continue
        for (names, pattern), job in named:
            if pattern is not None:
                known.computed.append(pattern)
            for name in names:
                mine = _with_condition(reach, job)
                known.posts[name] = max(known.posts.get(name, (0, "")), mine)
    return known


def _with_condition(reach: tuple[int, str], job: dict[str, Any]) -> tuple[int, str]:
    """Add what the ``if`` of a job changes. The condition is shown, not worked out."""
    if reach[0] != EVERY or "if" not in job:
        return reach
    condition = f"its job runs only if {_short(job['if'])}"
    # GitHub counts a skipped job as passed, but a skipped matrix job never gets the names of its parts.
    if "matrix" in (job.get("strategy") or {}) and (not job.get("name") or EXPRESSION.search(str(job["name"]))):
        return SOME, condition
    return EVERY, f", as passed too when it is skipped ({condition})"


# --------------------------------------------------------------- the report

def _state(found: Found, setting: str) -> tuple[Any, bool, str]:
    """(strictest value read, whether a source is unknown, the sources that say it)."""
    given = found.values[setting]
    values = [value for _, value in given if value is not None]
    unknown = [source for source, value in given if value is None]
    strictest = max(values, default=0 if setting == APPROVALS else False)
    sources = [source for source, value in given if value is not None and value == strictest]
    sources += [f"{source}: unknown" for source in unknown]
    return strictest, bool(unknown), "; ".join(dict.fromkeys(sources)) or "no rule"


def _show(found: Found, setting: str) -> str:
    value, unknown, sources = _state(found, setting)
    if unknown and not value:
        text = "unknown"
    elif setting == APPROVALS:
        text = f"at least {value}" if unknown else str(value)
    else:
        text = "yes" if value else "no"
    return f"{text}  [{sources}]"


def _show_checks(found: Found) -> str:
    unknown = "; ".join(f"{source}: unknown" for source in dict.fromkeys(found.checks_unknown))
    if unknown:
        return f"at least {len(found.checks)}  [{unknown}]" if found.checks else f"unknown  [{unknown}]"
    return str(len(found.checks)) if found.checks else "none  [no rule]"


def _compare_approvals(found: Found, policy: dict[str, Any]) -> tuple[str, str]:
    wants = policy["review"]["independent_reviewer_required"]
    count, _, _ = _state(found, APPROVALS)
    asks = [f"{count} approval{'s' if count != 1 else ''} on every pull request"] if count else []
    asks += [text for setting, text in (
        (LAST_PUSH, "an approval of the last push by someone else"),
        (OWNERS, "an approval by a code owner"),
        (NAMED, "an approval by named reviewers")) if _state(found, setting)[0]]
    unknown = any(_state(found, setting)[1] for setting in (APPROVALS, LAST_PUSH, OWNERS, NAMED))
    if asks and wants:
        return "same", f"the policy asks for an independent reviewer, and GitHub requires {', '.join(asks)}"
    if asks:
        return "differs", (f"GitHub requires {', '.join(asks)}; the policy asks for none before a merge, so the "
                           "automatic merge waits for a person")
    if unknown:
        return "unknown", "GitHub's rules could not be read completely, so an approval may be required"
    if found.unfamiliar:
        return "unknown", f"this command does not know {', '.join(dict.fromkeys(found.unfamiliar))}"
    if wants:
        return "differs", "the policy asks for an independent reviewer; GitHub requires no approval"
    return "same", "neither asks for an approval before a merge"


def _compare_checks(found: Found, policy: dict[str, Any]) -> list[tuple[str, str]]:
    wanted = policy["merge"]["required_check_names"]
    missing = [name for name in wanted if name not in found.checks]
    extra = [name for name in found.checks if name not in wanted]
    lines = []
    if extra:
        lines.append(("differs", f"GitHub requires, and the policy does not name: {', '.join(map(_plain, extra))}"))
    if found.checks_unknown:
        what = f"these of the policy were not found: {', '.join(missing)}" if missing else "more may be required"
        lines.append(("unknown", f"GitHub's rules could not be read completely; {what}"))
    elif missing:
        lines.append(("differs", f"the policy requires, and GitHub does not: {', '.join(missing)}. GitHub lets a "
                                 "person merge without them; the automatic merge follows the policy"))
    if found.waits:
        lines.append(("differs", "GitHub also holds a merge for a result that the policy does not name: "
                                 f"{', '.join(dict.fromkeys(found.waits))}"))
    return lines or [("same", "GitHub requires exactly the checks that the policy names")]


def _compare_method(found: Found, policy: dict[str, Any]) -> tuple[str, str]:
    method = policy["merge"]["method"]
    against = [f"{source} allows only {', '.join(map(_plain, allowed)) or 'nothing'}"
               for source, allowed in found.methods if allowed is not None and method not in allowed]
    if against:
        return "differs", f"the policy merges with {method}; {'; '.join(against)}"
    if RULESETS in found.unread or any(allowed is None for _, allowed in found.methods):
        return "unknown", f"the policy merges with {method}; the rulesets could not be read completely"
    return "same", f"the policy merges with {method}, and the rules allow it"


def compare(found: Found, policy: dict[str, Any]) -> list[str]:
    """One line for each subject that the policy and GitHub both speak about."""
    lines = [("approvals", *_compare_approvals(found, policy))]
    lines += [("checks", *line) for line in _compare_checks(found, policy)]
    lines.append(("merge method", *_compare_method(found, policy)))
    return [f"  {verdict}: {subject}  {text}" for subject, verdict, text in lines]


def build_report() -> tuple[str, bool]:
    """The text for the owner, and whether nothing in it is unknown."""
    found = Found()
    read_rulesets(found)
    read_protection(found)
    policy_problem = ""
    try:
        policy = selfdev_policy.load_policy(POLICY)
        selfdev_policy.validate_policy(policy)
    except (selfdev_policy.PolicyError, OSError, ValueError) as exc:
        policy_problem = _short(exc)
    complete = found.complete and not policy_problem

    lines = [f"Rules that GitHub enforces on {BRANCH} of {REPOSITORY}. This command read them and changed nothing.", ""]
    if not complete:
        lines += ["NOT COMPLETE: a part could not be read. Do not take what is marked unknown for safe.", ""]
    lines.append("Where the rules are kept")
    lines += [f"  {source:<19}{text}" for source, text in found.reads]
    lines += ["", "What they say"]
    lines += [f"  {setting:<41}{_show(found, setting)}" for setting in SETTINGS]
    lines.append(f"  {CHECKS:<41}{_show_checks(found)}")
    if found.checks:
        workflows = read_workflows()
        for name, given in found.checks.items():
            sources = ", ".join(dict.fromkeys(source for source, _ in given))
            lines.append(f"    {_plain(name)}  [{sources}] {workflows.verdict(name, [app for _, app in given])}")
    if found.others:
        lines += ["", "Also set, by GitHub's own names"]
        lines += [f"  - {text}" for text in found.others]
    lines += ["", "Compared with selfdev-policy.json of this checkout"]
    lines += [f"  unknown: the policy file cannot be used: {policy_problem}"] if policy_problem else compare(found, policy)
    lines += ["", "Not read: who may skip a ruleset. That list is under Settings, Rules, Rulesets."]
    return "\n".join(lines), complete


def main(argv: list[str] | None = None) -> int:
    """Print the report."""
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    text, complete = build_report()
    print(text)
    return 0 if complete else 1


if __name__ == "__main__":
    # Check names hold characters that an older Windows code page does not have.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
