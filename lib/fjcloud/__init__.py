"""Cloud services for FileJump Backup, behind one interface.

    backend = fjcloud.create_backend(settings)   # picks the backend for settings.PROVIDER
    backend.upload(["Documents/report.odt"])

Two layers, both pluggable:
  * StorageBackend (base.py): how files are moved. RcloneBackend (rclone_backend.py) is the built-in one.
  * Provider (providers.py): which service it is (FileJump, any rclone remote, ...): its backend, what it
    can do, and how to set up an account.
To add a service, see "Adding a cloud service" in README.md.
"""
from . import providers, rclone_backend  # noqa: F401  (importing registers them)
from .base import Area, Capabilities, PasswordProtected, Result, StorageBackend  # noqa: F401
from .providers import Provider  # noqa: F401
from .registry import (UnknownName, backends, create_backend, get_provider,  # noqa: F401
                       providers as all_providers, register_backend, register_provider)
