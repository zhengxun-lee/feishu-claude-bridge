"""Small, opt-in subset of PermissionRequest. Shared by the CLI hook and bridge."""

from pathlib import Path

TIMEOUT = 90


def _plain(value, limit):
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and value.isprintable()
        and bool(value.strip())
    )


def valid_questions(questions):
    if not isinstance(questions, list) or not 1 <= len(questions) <= 4:
        return False
    seen = set()
    for q in questions:
        if not isinstance(q, dict) or set(q) - {
            "header",
            "question",
            "multiSelect",
            "options",
        }:
            return False
        if not _plain(q.get("question"), 500) or q["question"] in seen:
            return False
        seen.add(q["question"])
        if "header" in q and not _plain(q["header"], 80):
            return False
        multi, options = q.get("multiSelect", False), q.get("options")
        if (
            type(multi) is not bool
            or not isinstance(options, list)
            or not 2 <= len(options) <= 4
        ):
            return False
        labels = set()
        for opt in options:
            if not isinstance(opt, dict) or set(opt) - {"label", "description"}:
                return False
            label = opt.get("label")
            if not _plain(label, 100) or label in labels or (multi and "," in label):
                return False
            labels.add(label)
            if (
                opt.get("description") != ""
                and "description" in opt
                and not _plain(opt["description"], 400)
            ):
                return False
    return True


def valid_edit(edit):
    if not isinstance(edit, dict) or set(edit) - {
        "file_path",
        "old_string",
        "new_string",
        "replace_all",
    }:
        return False
    if (
        not _plain(edit.get("file_path"), 300)
        or edit.get("replace_all", False) is not False
    ):
        return False
    old, new = edit.get("old_string"), edit.get("new_string")
    if not isinstance(old, str) or not old or not isinstance(new, str) or old == new:
        return False
    return (
        len(old) + len(new) <= 2400
        and old.count("\n") + new.count("\n") <= 48
        and all(c.isprintable() or c in "\n\t" for c in old + new)
    )


def proposal(raw, grant):
    if (
        raw.get("hook_event_name") != "PermissionRequest"
        or raw.get("agent_id")
        or "mcp_server" in raw
        or not grant.get("control")
        or not grant.get("replies")
    ):
        return None
    tool, data = raw.get("tool_name"), raw.get("tool_input")
    if not isinstance(data, dict):
        return None
    if (
        tool == "AskUserQuestion"
        and grant.get("questions")
        and set(data) == {"questions"}
        and valid_questions(data["questions"])
    ):
        return data
    if tool == "Edit" and grant.get("review_edits") and valid_edit(data):
        if not isinstance(raw.get("cwd"), str):
            return None
        cwd, path = Path(raw["cwd"]), Path(data["file_path"])
        try:
            if (
                cwd.is_absolute()
                and cwd.is_dir()
                and path.is_absolute()
                and path.is_relative_to(cwd.resolve(strict=True))
                and path.resolve(strict=True) == path
                and path.is_file()
                and path.stat().st_nlink == 1
            ):
                return {"edit": data}
        except (OSError, RuntimeError, ValueError):
            # A missing file or unresolved symlink cannot be reviewed remotely.
            return None
    return None


def hook_output(request, reply):
    """Translate only validated indices into the original, local option labels."""
    if not isinstance(reply, dict):
        return None
    if "edit" in request:
        if reply not in ({"edit": "allow"}, {"edit": "deny"}):
            return None
        decision = {"behavior": reply["edit"]}
        if reply["edit"] == "deny":
            decision["message"] = "The user declined this edit."
    else:
        questions = request["questions"]
        picks = reply.get("picks")
        if not isinstance(picks, list) or len(picks) != len(questions):
            return None
        answers = {}
        for q, indexes in zip(questions, picks):
            options = q["options"]
            if (
                not isinstance(indexes, list)
                or not indexes
                or (not q.get("multiSelect") and len(indexes) != 1)
                or any(type(i) is not int or not 0 <= i < len(options) for i in indexes)
                or len(set(indexes)) != len(indexes)
            ):
                return None
            answers[q["question"]] = ", ".join(options[i]["label"] for i in indexes)
        decision = {
            "behavior": "allow",
            "updatedInput": {"questions": questions, "answers": answers},
        }
    return {
        "hookSpecificOutput": {
            "hookEventName": "PermissionRequest",
            "decision": decision,
        }
    }
