"""The factory: backends and providers register themselves here; create_backend() builds the right one."""

_BACKENDS = {}
_PROVIDERS = {}


class UnknownName(ValueError):
    pass


def register_backend(name):
    """Class decorator: @register_backend("rclone") class RcloneBackend(StorageBackend): ..."""
    def deco(cls):
        cls.name = name
        _BACKENDS[name] = cls
        return cls
    return deco


def register_provider(cls):
    """Class decorator for Provider subclasses (registered under cls.name)."""
    _PROVIDERS[cls.name] = cls()
    return cls


def backends():
    return dict(_BACKENDS)


def providers():
    """All providers, in the order they're offered in setup and Settings."""
    return sorted(_PROVIDERS.values(), key=lambda p: (p.order, p.display_name))


def get_provider(name):
    try:
        return _PROVIDERS[name]
    except KeyError:
        raise UnknownName(f"Unknown cloud service {name!r}. Available: "
                          + ", ".join(p.name for p in providers())) from None


def create_backend(settings, provider_name=None):
    """The storage backend for the configured provider (settings.PROVIDER unless one is given)."""
    provider = get_provider(provider_name or settings.PROVIDER)
    try:
        cls = _BACKENDS[provider.backend]
    except KeyError:
        raise UnknownName(f"{provider.display_name} needs the {provider.backend!r} backend, which isn't installed. "
                          "Available: " + ", ".join(sorted(_BACKENDS))) from None
    return cls(settings, provider)
