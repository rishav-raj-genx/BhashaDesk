"""Public errors carry fixed safe messages, never exception bodies."""

import re


class DomainError(Exception):
    def __init__(self, code: str, safe_message: str, retryable: bool = False) -> None:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code):
            raise ValueError("Invalid domain error code")
        self.code = code
        self.safe_message = safe_message
        self.retryable = retryable
        super().__init__(safe_message)


class ValidationError(DomainError):
    def __init__(self) -> None:
        super().__init__("VALIDATION_FAILED", "The supplied data is invalid.")


class ConfigurationError(DomainError):
    def __init__(self, safe_message: str) -> None:
        super().__init__("CONFIGURATION_INVALID", safe_message)


class AuthorizationError(DomainError):
    def __init__(self) -> None:
        super().__init__("NOT_AUTHORIZED", "This operation is not authorized.")


class ExpiryError(DomainError):
    def __init__(self) -> None:
        super().__init__("TICKET_EXPIRED", "The approval ticket has expired.")


class LockoutError(DomainError):
    def __init__(self) -> None:
        super().__init__("TICKET_LOCKED", "The approval ticket is locked.")


class ConflictError(DomainError):
    def __init__(self) -> None:
        super().__init__("CONFLICT", "The operation conflicts with existing state.")


class StorageBusyError(DomainError):
    def __init__(self) -> None:
        super().__init__("STORAGE_BUSY", "Storage is busy; retry the operation.", retryable=True)


class DependencyError(DomainError):
    def __init__(self) -> None:
        super().__init__("DEPENDENCY_UNAVAILABLE", "A required dependency is unavailable.", True)


class StorageError(DomainError):
    def __init__(self) -> None:
        super().__init__("STORAGE_UNHEALTHY", "Durable storage is unavailable.")
