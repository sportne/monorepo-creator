"""Translate a self-contained JSON file to the existing migration CLI."""
import json
from pathlib import Path
import re

from git_tools import check


ROLES = ("b", "a", "analyze-tags")
VERSION = {"version_order", "tag_prefix"}
RELEASE = VERSION | {"tag_strategy", "combine_tags", "combine_tag", "output"}
OPTIONS = {
    "b": RELEASE | {"history", "large_files", "threshold_bytes", "protect_tag"},
    "a": RELEASE | {"input"},
    "analyze-tags": VERSION,
}


def unique_keys(pairs):
    result = {}
    for name, value in pairs:
        check(name not in result, f"Duplicate JSON key: {name}")
        result[name] = value
    return result


def string(value, name):
    check(isinstance(value, str) and value.strip() and "\0" not in value,
          f"{name} must be a nonempty string")
    return value


def legacy_rows(path):
    for number, line in enumerate(path.read_text().splitlines(), 1):
        fields = line.split()
        if fields and not fields[0].startswith("#"):
            yield f"{path}:{number}", fields


def project_rows(path, role, rows):
    check(isinstance(rows, list) and rows, "projects must be a nonempty array")
    allowed = {"id", "source", "folder", "shared_ref"}
    if role == "a":
        allowed.add("downstream_ref")
    for index, row in enumerate(rows):
        location = f"{path}: projects[{index}]"
        check(isinstance(row, dict), f"{location} must be an object")
        for key in row:
            check(key in allowed, f"{location}: unknown field {key!r}")
        fields = [string(row.get(key), f"{location}.{key}") for key in ("id", "source", "folder")]
        # Leave Git URLs and scp-style remotes such as git@host:group/repo alone.
        if not re.match(r"^[^/\\]+:", fields[1]):
            fields[1] = str(path.parent / fields[1])
        fields.append(string(row.get("shared_ref", "refs/heads/main"), f"{location}.shared_ref"))
        if role == "a":
            fields.append(string(row.get("downstream_ref", "main-plus"), f"{location}.downstream_ref"))
        yield location, fields


def options(data, path, role):
    """Use argparse for required arguments, choices and mutually exclusive options."""
    for key, value in data.items():
        check(key in OPTIONS[role], f"Unknown option for {role}: {key!r}")
        flag = "--" + key.replace("_", "-")
        if key == "combine_tags":
            check(value is None or isinstance(value, bool), "combine_tags must be true, false or null")
            if value:
                yield flag
        elif key == "combine_tag":
            check(isinstance(value, list), "combine_tag must be an array of tag names")
            for name in value:
                yield f"{flag}={string(name, key)}"
        elif value is None and key in VERSION | {"protect_tag", "tag_strategy"}:
            continue
        elif key == "threshold_bytes":
            check(type(value) is int and value > 0, "threshold_bytes must be a positive integer")
            yield f"{flag}={value}"
        else:
            if key != "tag_prefix" or value != "":
                string(value, key)
            if key in ("input", "output"):
                value = path.parent / value
            yield f"{flag}={value}"


def parse_args(parser, argv):
    preview = len(argv) == 2 and argv[0] == "analyze-tags" and not argv[1].startswith("-")
    if len(argv) == 1 and argv[0] not in ROLES and not argv[0].startswith("-"):
        path = Path(argv[0])
    elif preview or (len(argv) == 2 and argv[0] == "--config"):
        path = Path(argv[1])
    else:
        args = parser.parse_args(argv)
        args.project_rows = legacy_rows(args.config)
        args.disable_automatic_tags = False
        return args

    path = path.absolute()
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    check(isinstance(data, dict), f"{path}: expected a JSON object")
    role = data.pop("role", None)
    check(role in ROLES, f"{path}: role must be b, a or analyze-tags")
    check(not preview or role != "a", "Use B's config to preview releases")
    rows = data.pop("projects", None)
    args = parser.parse_args([role, *options(data, path, role)])
    if preview:
        args.role = "analyze-tags"
    args.disable_automatic_tags = data.get("combine_tags") is False and not data.get("combine_tag")
    args.project_rows = project_rows(path, role, rows)
    return args
