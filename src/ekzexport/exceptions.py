class EkzError(Exception):
    """Base exception for ekzexport errors."""


class MaintenanceError(EkzError):
    """Raised when the myEKZ portal appears to be offline for maintenance."""


class AuthenticationError(EkzError):
    """Raised when authentication with myEKZ fails."""
