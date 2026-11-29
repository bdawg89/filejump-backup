"""The kinds of job the queue runs: what each is called, what it touches (its claims), and who added it.

Claims are how jobs keep out of each other's way: ["path", rel] for a file or folder (overlapping paths
conflict), ["area", name] for a whole cloud area (e.g. the versions folder), ["everything"] for jobs that
touch all of it (the nightly mirror). The scheduler (fjqueue) runs jobs side by side unless claims conflict.
"""
import os

import fjbackup as fj


class Kind:
    def __init__(self, name, label, user=False, unique=False, claims=None, while_paused=False):
        self.name, self.label, self.user, self.unique = name, label, user, unique
        self.while_paused = while_paused  # read-only jobs (folder badges) still run while syncing is paused
        self._claims = claims

    def claims(self, job):
        if self._claims:
            return self._claims(job)
        return [["path", rel] for rel in path_claims(job)]


def path_claims(job):
    out = []
    for p in job.get("paths", []):
        rel = fj.rel_of(p)
        if rel:
            out.append(rel)
            if rel.endswith(fj.PLACEHOLDER_SUFFIX):  # a placeholder stands for the file or folder it brings back
                out.append(rel[:-len(fj.PLACEHOLDER_SUFFIX)])
    return out


KINDS = {}


def register(kind):
    KINDS[kind.name] = kind
    return kind


# Things you ask for (right-click / CLI). Their handlers live in bin/filejump (they use its dialogs).
for _name, _label in (("backup", "Back up now"), ("free", "Free up space"), ("download", "Download"),
                      ("open", "Download and open"), ("restore", "Restore a version")):
    register(Kind(_name, _label, user=True))


# The automatic jobs (handlers in fjsync).
EVERYTHING = lambda job: [["everything"]]  # noqa: E731
NOTHING = lambda job: []  # noqa: E731
register(Kind("sync", "Sync changed files", unique=True, claims=EVERYTHING))  # narrows after scanning
register(Kind("retry", "Retry failed uploads"))  # claims its files
register(Kind("mirror", "Nightly full check", claims=EVERYTHING))
register(Kind("rebuild-manifest", "Refresh the list of backed-up files", claims=NOTHING))
register(Kind("refresh-folders", "Refresh folder badges", unique=True, claims=NOTHING, while_paused=True))
register(Kind("prune-versions", "Remove old versions", claims=lambda job: [["area", "versions"]]))
register(Kind("tidy-logs", "Tidy old logs", claims=NOTHING))

ACTION_EXECUTOR = None  # bin/filejump sets this: it runs the right-click actions (they use its dialogs)


def execute(job):
    """(outcome, message, value) for any job."""
    if not get(job["kind"]).user:
        import fjsync
        return fjsync.run(job)
    if ACTION_EXECUTOR:
        return ACTION_EXECUTOR(job)
    import subprocess
    rc = subprocess.run([os.path.join(fj.BINDIR, "filejump"), "run-job", job["id"]]).returncode
    return ("done" if rc == 0 else "failed"), "", rc


def get(kind_name):
    return KINDS.get(kind_name) or Kind(kind_name, kind_name.replace("-", " ").capitalize())


def label(job):
    kind = get(job.get("kind") or job.get("command", ""))
    names = [os.path.basename(p.rstrip("/")) or p for p in job.get("paths", [])]
    if not names:
        return kind.label
    what = names[0] + (f" and {len(names) - 1} more" if len(names) > 1 else "")
    return f"{kind.label}: {what}"
