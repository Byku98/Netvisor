"""Auth request/response schemas."""

from pydantic import BaseModel, field_validator

# bcrypt 5.x raises ValueError for passwords longer than 72 UTF-8 bytes.
# Shared by RegisterRequest validation and the route's hash/verify guards so
# the two paths cannot drift.
MAX_PASSWORD_BYTES = 72


class RegisterRequest(BaseModel):
    username: str
    email: str
    password: str

    @field_validator("password")
    @classmethod
    def password_within_bcrypt_limit(cls, v: str) -> str:
        """Reject passwords over 72 UTF-8 bytes (bcrypt's hard limit).

        Measured in UTF-8 bytes, not characters: Pydantic max_length counts
        characters, which would let multibyte passwords past the limit.
        """
        if len(v.encode("utf-8")) > MAX_PASSWORD_BYTES:
            raise ValueError(
                f"Password must be at most {MAX_PASSWORD_BYTES} UTF-8 bytes long"
            )
        return v


class LoginRequest(BaseModel):
    usernameOrEmail: str
    password: str


class GoogleLoginRequest(BaseModel):
    idToken: str


class UserResponse(BaseModel):
    id: str
    username: str
    email: str
    hasGoogle: bool
    createdAt: str


class AuthResponse(BaseModel):
    user: UserResponse
