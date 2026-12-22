"""
User database helpers — authentication and user lookup.
"""

import psycopg2

from db_config import db_connection


class DatabaseError(Exception):
    """Custom exception for database operations"""
    pass


class DuplicateEmailError(DatabaseError):
    """Raised when a user email violates the unique constraint."""


def user_auth_version(user):
    """Return the stable JWT revocation version for a user record."""
    updated_at = user.get("updated_at") if user else None
    if updated_at is None:
        return None
    if hasattr(updated_at, "isoformat"):
        return updated_at.isoformat()
    return str(updated_at)


def create_user(email, password_hash, role, name):
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """INSERT INTO users (email, password_hash, role, name)
                   VALUES (%s, %s, %s, %s) RETURNING id""",
                (email, password_hash, role, name)
            )
            result = cursor.fetchone()
            user_id = result[0] if result else None
            conn.commit()

        return user_id

    except psycopg2.IntegrityError as e:
        raise DuplicateEmailError("Email already exists") from e
    except DatabaseError:
        raise
    except Exception as e:
        raise DatabaseError("Error creating user") from e


def get_user_by_email(email):
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """SELECT id, email, password_hash, role, name, created_at, updated_at, sector_id
                   FROM users WHERE email = %s""",
                (email,)
            )
            row = cursor.fetchone()

        if row:
            return {
                'id': row[0],
                'email': row[1],
                'password_hash': row[2],
                'role': row[3],
                'name': row[4],
                'created_at': row[5],
                'updated_at': row[6],
                'sector_id': row[7]
            }
        return None

    except Exception as e:
        raise DatabaseError("Error retrieving user by email") from e


def get_session_user(user_id, session_id):
    """The account a staff token names, or None once that session was signed out."""
    return _user_by_id(
        user_id,
        " AND NOT EXISTS (SELECT 1 FROM revoked_sessions WHERE session_id = %s)",
        (session_id,),
    )


def revoke_session(session_id, expires_at):
    """End one staff session until its last token has expired; drop entries past that."""
    with db_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM revoked_sessions WHERE expires_at < CURRENT_TIMESTAMP")
        cursor.execute(
            "INSERT INTO revoked_sessions (session_id, expires_at) VALUES (%s, %s) "
            "ON CONFLICT (session_id) DO NOTHING",
            (session_id, expires_at),
        )
        conn.commit()


def get_user_by_id(user_id):
    return _user_by_id(user_id)


def _user_by_id(user_id, condition="", params=()):
    try:
        with db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """SELECT id, email, role, name, created_at, updated_at, sector_id
                   FROM users WHERE id = %s""" + condition,
                (user_id, *params)
            )
            row = cursor.fetchone()

        if row:
            return {
                'id': row[0],
                'email': row[1],
                'role': row[2],
                'name': row[3],
                'created_at': row[4],
                'updated_at': row[5],
                'sector_id': row[6]
            }
        return None

    except Exception as e:
        raise DatabaseError("Error retrieving user by ID") from e
