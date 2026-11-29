"""Cloud services. A Provider says which backend reaches the service, what the service can and can't do,
and how to set up an account for it. To add one, subclass Provider and decorate it with @register_provider."""
import dataclasses

from .registry import register_provider


class Provider:
    name = ""               # stored in config: [backup] provider
    display_name = ""       # shown in setup and Settings
    backend = "rclone"      # which registered StorageBackend talks to it
    order = 50              # position in lists
    capability_overrides = {}  # e.g. {"modtimes": False}
    setup_help = ""         # how to create the account/remote, shown in setup and Settings

    def capabilities(self, base):
        return dataclasses.replace(base, **self.capability_overrides)

    def matches(self, kind):
        """Whether an existing account/remote of this kind (e.g. rclone type "webdav") can be this service."""
        return True

    def backend_options(self):
        """Extra options the backend adds to transfers for this service (rclone flags for rclone ones)."""
        return []

    def default_cloud_name(self):
        return self.display_name


@register_provider
class FileJump(Provider):
    name = "filejump"
    display_name = "FileJump"
    order = 10
    WEBDAV_URL = "https://uploads.filejump.com/dav"
    # FileJump's WebDAV keeps no modification times or checksums: files are compared by size only.
    capability_overrides = {"modtimes": False, "hashes": False}
    setup_help = (
        "FileJump is reached over WebDAV. Create the remote with `rclone config`:\n"
        "  n (new remote), name: filejump, storage: webdav,\n"
        f"  url: {WEBDAV_URL}, vendor: other,\n"
        "  user: your FileJump e-mail, password: your FileJump password.")

    def matches(self, kind):
        return kind == "webdav"


@register_provider
class GenericRclone(Provider):
    name = "rclone"
    display_name = "Any rclone remote"
    order = 99
    setup_help = (
        "Works with any of rclone's 70+ storage services (Google Drive, OneDrive, Dropbox, S3, SFTP, ...).\n"
        "Create the remote with `rclone config`; see rclone.org/docs for your service.")

    def default_cloud_name(self):
        return "the cloud"
