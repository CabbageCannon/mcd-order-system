from __future__ import annotations

from fastapi import HTTPException


class BusinessError(HTTPException):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(status_code=status_code, detail={"code": code, "message": message})
        self.code = code

