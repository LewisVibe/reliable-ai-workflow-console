class StoreError(RuntimeError):
    """Base persistence error."""


class ItemNotFound(StoreError):
    pass


class IdempotencyConflict(StoreError):
    pass


class VersionConflict(StoreError):
    pass


class InvalidTransition(StoreError):
    pass
