"""Spot files that were moved or renamed on this computer, and move their copies in the cloud instead of
uploading them again (renaming a folder of photos shouldn't mean uploading it all over).

A local file counts as moved when it isn't in the backup under its own path, and exactly one file in the
backup with the same name and size no longer exists locally, with no other new local file sharing that
name and size. Only files of MIN_SIZE or more are matched: small files are cheap to upload, and are where
same-name-same-size collisions happen. Anything not matched is uploaded as usual.
"""
import os
import sqlite3
import sys

import fjbackup as fj
from fjcloud import Area

MIN_SIZE = 1024 * 1024


def _manifest():
    """The manifest read-only, or None if there isn't one yet."""
    if not os.path.exists(fj.MANIFEST):
        return None
    try:
        return sqlite3.connect(f"file:{fj.MANIFEST}?mode=ro", uri=True)
    except sqlite3.Error:
        return None


def find_moves(local_big):
    """local_big: [(rel, size)] of local files of MIN_SIZE or more. Returns [(old_rel, new_rel, size)]."""
    db = _manifest()
    if db is None:  # no list of what's in the cloud: never guess
        return []
    try:
        new_by_key = {}
        for rel, size in local_big:
            if db.execute("SELECT 1 FROM files WHERE path = ?", (rel,)).fetchone():
                continue  # already in the backup at this path (perhaps an older version): not a move
            new_by_key.setdefault((os.path.basename(rel), size), []).append(rel)
        if not new_by_key:
            return []
        gone_by_key = {}
        for rel, size in db.execute("SELECT path, size FROM files WHERE size >= ?", (MIN_SIZE,)):
            key = (os.path.basename(rel), size)
            if key in new_by_key and not os.path.lexists(os.path.join(fj.HOME, rel)):
                gone_by_key.setdefault(key, []).append(rel)
    except sqlite3.Error:
        return []
    finally:
        db.close()
    return [(gone_by_key[key][0], new[0], key[1]) for key, new in new_by_key.items()
            if len(new) == 1 and len(gone_by_key.get(key, ())) == 1]


def apply_moves(backend, moves):
    """Move (or, out of a never-delete folder, copy) the cloud copies. Returns the new paths now in the backup."""
    if not moves:
        return set()
    keep = tuple(d + "/" for d in fj.NEVER_DELETE)
    to_move = [(old, new) for old, new, _ in moves if not old.startswith(keep)]
    to_copy = [(old, new) for old, new, _ in moves if old.startswith(keep)]  # deleting there never removes
    if to_move:
        backend.move_many(Area.BACKUP, to_move)
    if to_copy:
        backend.copy_many(Area.BACKUP, to_copy)
    sizes = {new: size for _, new, size in moves}
    try:
        there = backend.sizes(Area.BACKUP, list(sizes))
    except RuntimeError:
        return set()
    done = {new for new, size in sizes.items() if there.get(new) == size}
    fj.manifest_update(upsert=[(new, sizes[new]) for new in done],
                       delete=[old for old, new in to_move if new in done])
    if done:
        total = sum(sizes[n] for n in done)
        print(f"Moved {len(done)} file(s) ({fj.human_size(total)}) in {fj.CLOUD_NAME} instead of uploading them "
              f"again{f'; {len(moves) - len(done)} will be uploaded' if len(done) < len(moves) else ''}.",
              file=sys.stderr)
    return done


def move_instead_of_upload(backend, local_big):
    """find_moves + apply_moves, if detect_moves is on. Returns the new paths that no longer need uploading."""
    if not fj.DETECT_MOVES:
        return set()
    return apply_moves(backend, find_moves(local_big))
