"""Local validation for remote desktop connections."""


def remote_credentials(username: str, password: str) -> tuple[str, str]:
    username = username.strip()
    if not username:
        raise ValueError("Enter a username")
    if not password.strip():
        raise ValueError("Enter a password")
    return username, password
