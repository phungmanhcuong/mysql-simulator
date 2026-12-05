"""DB-API exceptions shaped like PyMySQL's: `args` is (MySQL error number, message)."""


class Error(Exception):
    pass


class InterfaceError(Error):
    pass


class DatabaseError(Error):
    pass


class DataError(DatabaseError):
    pass


class OperationalError(DatabaseError):
    pass


class IntegrityError(DatabaseError):
    pass


class InternalError(DatabaseError):
    pass


class ProgrammingError(DatabaseError):
    pass


class NotSupportedError(DatabaseError):
    pass


class NotSimulated(NotSupportedError):
    """The statement uses something this simulator does not cover (see docs/limits.md)."""

    def __init__(self, message: str):
        super().__init__(1235, message)


# error number -> exception class, as PyMySQL maps them
CLASSES = {1062: IntegrityError, 1048: IntegrityError, 1451: IntegrityError, 1452: IntegrityError, 1364: OperationalError,
           3819: OperationalError, 1406: DataError, 1366: DataError, 1264: DataError, 1292: OperationalError,
           1050: OperationalError, 1051: OperationalError, 1054: OperationalError, 1146: ProgrammingError,
           1064: ProgrammingError, 1060: OperationalError, 1091: OperationalError, 1305: OperationalError,
           1052: OperationalError, 1701: OperationalError, 1136: OperationalError}


def make(number: int, message: str) -> Error:
    return CLASSES.get(number, OperationalError)(number, message)
