"""A pure-Python storage backend over local folders, for tests only.

It never runs rclone, so running the app's scenarios through it proves that the app reaches the cloud
only through the StorageBackend interface. Locations are plain absolute folder paths.
"""
import filecmp
import os
import shutil
import time
from datetime import datetime

from fjcloud import Area, Capabilities, Provider, Result, StorageBackend, register_backend, register_provider


@register_backend("test-local")
class LocalFolderBackend(StorageBackend):
    default_capabilities = Capabilities(live_progress=False)
    calls = []  # every operation, so tests can check nothing bypassed the interface

    def _root(self, area):
        loc = self.location(area)
        if not os.path.isabs(loc):
            raise RuntimeError(f"no such location: {loc}")
        return loc

    def _log(self, *what):
        self.calls.append(what)

    def _put(self, src, dst):
        """Copy src over dst; a different existing dst is kept in today's versions folder first."""
        if os.path.isfile(dst):
            if filecmp.cmp(src, dst, shallow=False):
                return
            rel = os.path.relpath(dst, self._root(Area.BACKUP))
            keep = os.path.join(self._root(Area.VERSIONS), f"{datetime.now():%F}", rel)
            os.makedirs(os.path.dirname(keep), exist_ok=True)
            os.replace(dst, keep)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)

    def _each(self, rels, action):
        failed = 0
        for rel in rels:
            try:
                action(rel)
            except OSError:
                failed += 1
        return Result(1 if failed else 0, "", f"{failed} failed" if failed else "")

    def upload(self, rels):
        self._log("upload", tuple(rels))
        try:
            root = self._root(Area.BACKUP)
        except RuntimeError as e:
            return Result(1, "", str(e))
        return self._each(rels, lambda r: self._put(os.path.join(self.settings.HOME, r), os.path.join(root, r)))

    def mirror(self, never_delete):
        self._log("mirror", tuple(never_delete))
        try:
            root = self._root(Area.BACKUP)
        except RuntimeError as e:
            return Result(1, "", str(e))
        excludes = self.settings.Excludes()
        home = self.settings.HOME
        local = set()
        for dirpath, dirnames, files in os.walk(home):
            drel = os.path.relpath(dirpath, home)
            drel = "" if drel == "." else drel + "/"
            dirnames[:] = [d for d in dirnames if not excludes.dir_excluded(drel + d)]
            local |= {drel + f for f in files if self.settings.is_regular(os.path.join(dirpath, f))
                      and not excludes.file_excluded(drel + f)}
        result = self._each(sorted(local), lambda r: self._put(os.path.join(self.settings.HOME, r),
                                                               os.path.join(root, r)))
        keep = tuple(d + "/" for d in never_delete)
        for rel, _ in list(self.iter_sizes(Area.BACKUP)):
            if rel not in local and not rel.startswith(keep) and not excludes.file_excluded(rel):
                dest = os.path.join(self._root(Area.VERSIONS), f"{datetime.now():%F}", rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                os.replace(os.path.join(root, rel), dest)
        return result

    def download(self, area, rels, dest_root):
        self._log("download", area, tuple(rels))
        root = self._root(area)
        return self._each(rels, lambda r: self._copy(os.path.join(root, r), os.path.join(dest_root, r)))

    @staticmethod
    def _copy(src, dst):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)

    def download_one(self, area, rel, local_path):
        self._log("download_one", area, rel)
        return self._each([rel], lambda r: self._copy(os.path.join(self._root(area), r), local_path))

    def upload_one(self, local_path, area, rel):
        self._log("upload_one", area, rel)
        return self._each([rel], lambda r: self._copy(local_path, os.path.join(self._root(area), r)))

    def move(self, src, dst, rels):
        self._log("move", src, dst, tuple(rels))
        return self._each(rels, lambda r: self._move(os.path.join(self._root(src), r), os.path.join(self._root(dst), r)))

    @staticmethod
    def _move(a, b):
        os.makedirs(os.path.dirname(b), exist_ok=True)
        os.replace(a, b)

    def move_one(self, src, src_rel, dst, dst_rel):
        self._log("move_one", src, src_rel, dst, dst_rel)
        return self._each([src_rel], lambda r: self._move(os.path.join(self._root(src), r),
                                                          os.path.join(self._root(dst), dst_rel)))

    def copy_one(self, src, src_rel, dst, dst_rel):
        self._log("copy_one", src, src_rel, dst, dst_rel)
        return self._each([src_rel], lambda r: self._copy(os.path.join(self._root(src), r),
                                                          os.path.join(self._root(dst), dst_rel)))

    def delete(self, area, rels):
        self._log("delete", area, tuple(rels))
        return self._each(rels, lambda r: os.remove(os.path.join(self._root(area), r)))

    def prune(self, area, older_than_days):
        self._log("prune", area, older_than_days)
        cutoff = time.time() - older_than_days * 86400
        root = self._root(area)
        for dirpath, _, files in os.walk(root, topdown=False):
            for f in files:
                if os.path.getmtime(os.path.join(dirpath, f)) < cutoff:
                    os.remove(os.path.join(dirpath, f))
            if dirpath != root and not os.listdir(dirpath):
                os.rmdir(dirpath)
        return Result(0)

    def sizes(self, area, rels):
        self._log("sizes", area, tuple(rels))
        root = self._root(area)
        return {r: os.path.getsize(os.path.join(root, r)) for r in rels if os.path.isfile(os.path.join(root, r))}

    def iter_sizes(self, area):
        self._log("iter_sizes", area)
        root = self._root(area)
        for dirpath, _, files in os.walk(root):
            for f in files:
                full = os.path.join(dirpath, f)
                yield os.path.relpath(full, root), os.path.getsize(full)

    def list_dirs(self, area):
        self._log("list_dirs", area)
        root = self._root(area)
        return sorted(d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d))) if os.path.isdir(root) else []


@register_provider
class TestLocal(Provider):
    name = "test-local"
    display_name = "Local folders (tests)"
    backend = "test-local"
    order = 1000
