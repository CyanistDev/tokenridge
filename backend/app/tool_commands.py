"""Which kubectl, helm and curl command lines a task may run (checked by the app, and again by the agent).

A task's command line is split into words the way a shell would split it (shlex), but no shell ever
runs it: the agent starts the tool directly with these words, so `;`, `|`, `$( )` and `&&` are plain
text. Every word is then judged by an allow-list: known subcommands, known options (in every form:
`--opt value`, `--opt=value`, `-o value`, `-ovalue`, bundled short flags), and checked values.
Anything unknown is refused, so no option can run a program, read or write the agent's files, or
send the kubeconfig's credentials to another server.
"""

import re
import shlex
from dataclasses import dataclass, field
from urllib.parse import urlsplit

TOOLS = ("kubectl", "helm", "curl")
TASK_TOOLS = (*TOOLS, "bash")  # bash runs a script: no allow-list, see tool_access for who may
LINE_MAX = 2000
SCRIPT_MAX = 100_000
WORDS_MAX = 200
# Control characters other than spaces and line breaks: a NUL or escape code has no use in a command.
CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f\x7f]")
# The only options that may come before the subcommand: the tool itself knows these there. Any other
# option there can make the tool read the next word as its value, so it would run another command
# than the one checked here ("--force get certificate approve x").
BEFORE_SUBCOMMAND = {
    "kubectl": frozenset({"-n", "--namespace", "--context", "--request-timeout"}),
    "helm": frozenset({"-n", "--namespace", "--kube-context"}),
}


class CommandRefused(ValueError):
    """The command line is not allowed; the text says which word and why."""


@dataclass(frozen=True)
class Option:
    takes_value: bool = False
    # For an option with a value: returns why the value is refused, or "".
    check_value: object = None
    # For a flag: values allowed after "=" (e.g. --all-namespaces=true).
    flag_values: frozenset = field(default_factory=lambda: frozenset({"true", "false"}))


def _value(check=None) -> Option:
    return Option(takes_value=True, check_value=check)


FLAG = Option()


def _options(**named: Option) -> dict[str, Option]:
    """Keyword names use _ for -; a key "x__y" means the short form -x and the long form --y."""
    table = {}
    for key, option in named.items():
        if "__" in key:
            short, long = key.split("__")
            table["-" + short] = option
            table["--" + long.replace("_", "-")] = option
        elif len(key) == 1:
            table["-" + key] = option
        else:
            table["--" + key.replace("_", "-")] = option
    return table


# ---- value checks: each returns why a value is refused, or ""


def _http_address(value: str) -> str:
    parts = urlsplit(value)
    if not value.startswith(("http://", "https://")) or parts.scheme not in ("http", "https") or not parts.netloc:
        return f'"{value}" is not an http:// or https:// address'
    return ""


def _no_file(value: str) -> str:
    return f'"{value}": reading a file with @ is not allowed' if value.startswith("@") else ""


def _kubectl_output(value: str) -> str:
    if value in ("json", "yaml", "wide", "name") or value.startswith(("jsonpath=", "custom-columns=")):
        return ""
    return f'output "{value}" is not allowed: use json, yaml, wide, name, jsonpath=… or custom-columns=…'


def _one_of(*allowed: str):
    def check(value: str) -> str:
        return "" if value in allowed else f'"{value}" is not allowed: use {", ".join(allowed)}'

    return check


def _number(value: str) -> str:
    try:
        float(value)
    except ValueError:
        return f'"{value}" is not a number'
    return ""


def _write_out(value: str) -> str:
    if value.startswith("@"):
        return _no_file(value)
    if "%output{" in value:
        return '"%output{": writing a file is not allowed'
    return ""


# ---- the tools

KUBECTL_SUBCOMMANDS: dict[str, frozenset | None] = {
    "get": None,
    "describe": None,
    "logs": None,
    "rollout": frozenset({"status", "restart", "undo", "history", "pause", "resume"}),
    "scale": None,
    "set": frozenset({"env", "image", "resources"}),
    "patch": None,
    "annotate": None,
    "label": None,
    "wait": None,
    "delete": None,  # pods only (checked below)
    "top": frozenset({"pod", "pods", "node", "nodes"}),
    "apply": None,  # only the YAML pasted with the task (the agent adds it as -f); no file of its own
}
KUBECTL_DELETABLE = ("pod", "pods", "po")
KUBECTL_OPTIONS = _options(
    n__namespace=_value(),
    context=_value(),
    l__selector=_value(),
    o__output=_value(_kubectl_output),
    A__all_namespaces=FLAG,
    timeout=_value(),
    request_timeout=_value(),
    replicas=_value(_number),
    current_replicas=_value(_number),
    type=_value(_one_of("json", "merge", "strategic")),
    p__patch=_value(),
    to_revision=_value(_number),
    _for=_value(),
    tail=_value(_number),
    since=_value(),
    since_time=_value(),
    previous=FLAG,
    c__container=_value(),
    e__env=_value(),
    limits=_value(),
    requests=_value(),
    overwrite=FLAG,
    all=FLAG,
    field_selector=_value(),
    show_labels=FLAG,
    no_headers=FLAG,
    sort_by=_value(),
    grace_period=_value(_number),
    force=FLAG,
    dry_run=_value(_one_of("none", "client", "server")),
)
# "_for" stands for --for ("for" is a Python keyword).
KUBECTL_OPTIONS["--for"] = KUBECTL_OPTIONS.pop("---for")

HELM_SUBCOMMANDS: dict[str, frozenset | None] = {
    "upgrade": None,
    "rollback": None,
    "status": None,
    "history": None,
    "list": None,
    "ls": None,
    "get": frozenset({"values", "manifest"}),
    "uninstall": None,
}
HELM_OPTIONS = _options(
    n__namespace=_value(),
    kube_context=_value(),
    version=_value(),
    set=_value(),
    set_string=_value(),
    set_json=_value(),
    reuse_values=FLAG,
    reset_values=FLAG,
    reset_then_reuse_values=FLAG,
    # helm 4: --wait alone = "watcher"; --atomic became --rollback-on-failure, --force --force-replace.
    wait=Option(flag_values=frozenset({"true", "false", "watcher", "hookOnly", "legacy"})),
    wait_for_jobs=FLAG,
    timeout=_value(),
    rollback_on_failure=FLAG,
    cleanup_on_fail=FLAG,
    force_replace=FLAG,
    force_conflicts=FLAG,
    server_side=_value(_one_of("true", "false", "auto")),
    i__install=FLAG,
    create_namespace=FLAG,
    description=_value(),
    o__output=_value(_one_of("table", "json", "yaml")),
    repo=_value(_http_address),
    max=_value(_number),
    A__all_namespaces=FLAG,
    a__all=FLAG,
    filter=_value(),
    revision=_value(_number),
    keep_history=FLAG,
    dry_run=Option(flag_values=frozenset({"true", "false", "none", "client", "server"})),
)

CURL_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")
CURL_OPTIONS = _options(
    X__request=_value(_one_of(*CURL_METHODS)),
    H__header=_value(_no_file),
    d__data=_value(_no_file),
    data_raw=_value(),
    json=_value(_no_file),
    i__include=FLAG,
    I__head=FLAG,
    s__silent=FLAG,
    S__show_error=FLAG,
    f__fail=FLAG,
    L__location=FLAG,
    G__get=FLAG,
    compressed=FLAG,
    max_time=_value(_number),
    connect_timeout=_value(_number),
    retry=_value(_number),
    u__user=_value(),
    w__write_out=_value(_write_out),
    A__user_agent=_value(),
    e__referer=_value(),
)
CURL_SKIP_CERT = _options(k__insecure=FLAG)

TABLES = {"kubectl": KUBECTL_OPTIONS, "helm": HELM_OPTIONS, "curl": CURL_OPTIONS}
# Options that mean something else in one subcommand: kubectl logs -p is --previous (a plain flag),
# elsewhere -p is --patch (with a value).
SUBCOMMAND_OPTIONS = {("kubectl", "logs"): _options(p__previous=FLAG)}


# ---- splitting into options and the other words


def _refuse_option(tool: str, word: str) -> CommandRefused:
    return CommandRefused(f'"{word}" is not allowed in {tool} tasks')


def _check_value(tool: str, name: str, option: Option, value: str) -> None:
    if option.check_value:
        problem = option.check_value(value)
        if problem:
            raise CommandRefused(f"{name}: {problem}")


def _long_option(tool: str, table: dict, word: str, rest: list[str]) -> list[str]:
    """`--name`, `--name value` or `--name=value`; returns the words it used up after this one."""
    name, has_value, value = word.partition("=")
    option = table.get(name)
    if option is None:
        raise _refuse_option(tool, name)
    if has_value and tool == "curl":
        raise CommandRefused(f'"{word}": curl takes {name} and its value as two words ({name} value)')
    if not option.takes_value:
        if has_value and value not in option.flag_values:
            raise CommandRefused(f'{name}: "{value}" is not allowed')
        return []
    if has_value:
        _check_value(tool, name, option, value)
        return []
    return _next_word_value(tool, name, option, rest)


def _next_word_value(tool: str, name: str, option: Option, rest: list[str]) -> list[str]:
    """The value of an option given as the next word. A next word that looks like an option is
    refused: the tool might read it as an option, so it would pass here unchecked."""
    if not rest:
        raise CommandRefused(f"{name} needs a value")
    if rest[0].startswith("-"):
        if tool == "curl":  # curl has no --name=value form
            raise CommandRefused(f'{name}: a value starting with "-" is not possible in curl tasks')
        raise CommandRefused(f'{name}: a value starting with "-" must be written as {name}=value (long form)')
    _check_value(tool, name, option, rest[0])
    return rest[:1]


def _short_options(tool: str, table: dict, word: str, rest: list[str]) -> list[str]:
    """`-x`, `-x value`, `-xvalue` or bundled flags like `-sS`; returns the words used up after it."""
    letters = word[1:]
    for position, letter in enumerate(letters):
        name = "-" + letter
        option = table.get(name)
        if option is None:
            raise _refuse_option(tool, name)
        if not option.takes_value:
            continue
        attached = letters[position + 1 :]
        if attached:
            _check_value(tool, name, option, attached.removeprefix("="))
            return []
        return _next_word_value(tool, name, option, rest)
    return []


def _split(tool: str, words: list[str], table: dict) -> tuple[list[str], set[str], list[CommandRefused]]:
    """The words that are not options (in order), the option names used, and the refused options
    (reported after the subcommand, which says more: "exec is not allowed" rather than "-i")."""
    positional, used, problems = [], set(), []
    index = 0
    while index < len(words):
        word = words[index]
        rest = words[index + 1 :]
        taken: list[str] = []
        try:
            if word in ("--", "-"):
                raise _refuse_option(tool, word)
            if word.startswith("-") and not positional:
                _check_before_subcommand(tool, word)
            if word.startswith("--"):
                used.add(word.partition("=")[0])
                taken = _long_option(tool, table, word, rest)
            elif word.startswith("-"):
                used.update("-" + letter for letter in word[1:2])
                taken = _short_options(tool, table, word, rest)
            else:
                positional.append(word)
        except CommandRefused as refused:
            problems.append(refused)
        index += 1 + len(taken)
    return positional, used, problems


def _check_before_subcommand(tool: str, word: str) -> None:
    allowed = BEFORE_SUBCOMMAND.get(tool)
    name = word.partition("=")[0] if word.startswith("--") else word[:2]
    if allowed is not None and name not in allowed:
        raise CommandRefused(
            f'"{name}" must come after the {tool} command (only {", ".join(sorted(allowed))} may come before it)'
        )


# ---- per tool: subcommands and the other words


def _subcommand(tool: str, positional: list[str], subcommands: dict) -> None:
    if not positional:
        raise CommandRefused(f"{tool} tasks need a subcommand: {', '.join(subcommands)}")
    sub = positional[0]
    if sub not in subcommands:
        raise CommandRefused(f'"{sub}" is not allowed: {tool} tasks may use {", ".join(subcommands)}')
    second = subcommands[sub]
    if second is not None and (len(positional) < 2 or positional[1] not in second):
        got = positional[1] if len(positional) > 1 else "nothing"
        raise CommandRefused(f'"{tool} {sub} {got}" is not allowed: use {", ".join(sorted(second))}')


def _kubectl(positional: list[str], used: set[str]) -> None:
    _subcommand("kubectl", positional, KUBECTL_SUBCOMMANDS)
    if positional[0] == "apply" and len(positional) > 1:
        raise CommandRefused(f'"{positional[1]}": kubectl apply takes only the YAML pasted with the task')
    if positional[0] == "delete":
        _delete_pods_only(positional[1:])


def _delete_pods_only(targets: list[str]) -> None:
    """`delete pod a b`, `delete pods -l x` or `delete pod/a pod/b`: every name must be a pod."""
    refused = next((t for t in targets if "," in t), None)
    if not targets or refused:
        raise CommandRefused(f'"{refused or "nothing"}": kubectl tasks may delete pods only (one kind, no commas)')
    if "/" in targets[0]:
        kinds = [(t, t.split("/")[0]) for t in targets]
    else:
        kinds = [(targets[0], targets[0])] + [(t, t.split("/")[0]) for t in targets[1:] if "/" in t]
    for target, kind in kinds:
        if kind not in KUBECTL_DELETABLE:
            raise CommandRefused(f'"{target}": kubectl tasks may delete pods only')


def _helm(positional: list[str], used: set[str]) -> None:
    _subcommand("helm", positional, HELM_SUBCOMMANDS)
    if positional[0] != "upgrade":
        return
    if len(positional) < 3:
        raise CommandRefused("helm upgrade needs a release name and a chart")
    chart = positional[2]
    if chart.startswith("oci://"):
        problem = (
            ""
            if len(chart) > len("oci://") and not chart.startswith("oci:///")
            else f'"{chart}" is not a registry address'
        )
    elif chart.startswith((".", "/", "~")) or "\\" in chart:
        problem = f'"{chart}": charts from folders or files on the agent are not allowed'
    elif "--repo" not in used:
        problem = f'chart "{chart}" needs --repo https://… (or use an oci:// address): a plain name means a folder on the agent'
    elif "/" in chart or ":" in chart:
        problem = f'"{chart}": with --repo, give the chart name only'
    else:
        problem = ""
    if problem:
        raise CommandRefused(problem)


def _curl(positional: list[str], used: set[str]) -> None:
    if not positional:
        raise CommandRefused("curl tasks need one http:// or https:// address")
    if len(positional) > 1:
        raise CommandRefused(f'"{positional[1]}": curl tasks call one address')
    problem = _http_address(positional[0])
    if problem:
        raise CommandRefused(problem)


RULES = {"kubectl": _kubectl, "helm": _helm, "curl": _curl}
SUBCOMMANDS = {"kubectl": KUBECTL_SUBCOMMANDS, "helm": HELM_SUBCOMMANDS}


def subcommand_of(tool: str, words: list[str]) -> str:
    """The first word that is not an option ("apply" in `-n llm apply`), or "" when there is none."""
    positional, _, _ = _split(tool, words, TABLES[tool])
    return positional[0] if positional else ""


def check_script(script: str) -> None:
    if not script.strip():
        raise CommandRefused("Write the bash script")
    if len(script) > SCRIPT_MAX:
        raise CommandRefused(f"The script is longer than {SCRIPT_MAX:,} characters")
    if CONTROL.search(script):
        raise CommandRefused("The script has a control character (such as NUL): write plain text only")


def check(tool: str, line: str, skip_cert_check: bool = False) -> list[str]:
    """The words to pass to `tool` (after its name), or CommandRefused saying why not. A bash script
    has no words: it is checked for size and plain text only."""
    if tool == "bash":
        check_script(line)
        return []
    if tool not in TOOLS:
        raise CommandRefused(f'"{tool}" is not a task tool: use {", ".join(TASK_TOOLS)}')
    if len(line) > LINE_MAX:
        raise CommandRefused(f"The command line is longer than {LINE_MAX:,} characters")
    if CONTROL.search(line):
        raise CommandRefused("The command line has a control character (such as NUL): write plain text only")
    try:
        words = shlex.split(line)
    except ValueError as exc:
        raise CommandRefused(f"The command line has a quote that is not closed ({exc})") from exc
    if not words:
        raise CommandRefused(f"Write the {tool} command line (what comes after the word {tool})")
    if len(words) > WORDS_MAX:
        raise CommandRefused(f"The command line has more than {WORDS_MAX} words")
    table = {**TABLES[tool], **(CURL_SKIP_CERT if tool == "curl" and skip_cert_check else {})}
    positional, used, problems = _split(tool, words, table)
    special = SUBCOMMAND_OPTIONS.get((tool, positional[0] if positional else ""))
    if special:  # judge again with this subcommand's own meaning of its options
        table = {**table, **special}
        positional, used, problems = _split(tool, words, table)
    # A refused subcommand says more than its options ("exec is not allowed" rather than "-i").
    if tool in SUBCOMMANDS:
        _subcommand(tool, positional, SUBCOMMANDS[tool])
    if problems:
        raise problems[0]
    RULES[tool](positional, used)
    return words
