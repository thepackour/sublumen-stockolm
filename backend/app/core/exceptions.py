from app.core.error_code import ErrorCode


class ProjectException(Exception):

    def __init__(self, error_code: ErrorCode, message: str | None = None):
        self.status = error_code.status
        self.code = error_code.code
        self.message = message or error_code.message
        super().__init__(self.message)
