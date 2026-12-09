class E2MCError(Exception):
    """Base error for all E2MC failures."""


class DocumentError(E2MCError):
    """Raised when the storyboard / document input is invalid."""


class AssetError(E2MCError):
    """Raised when a required source asset is missing or unusable."""


class RenderError(E2MCError):
    """Raised when rendering fails."""


class VerifyError(E2MCError):
    """Raised when output verification fails."""


class JobError(E2MCError):
    """Raised when job state is invalid."""
