import sqlite3
from typing import Optional


class PlayerDatabase:
    def __init__(self, db_path: str = "players.db"):
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._create_tables()

    def _create_tables(self) -> None:
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS Player (
                id      TEXT PRIMARY KEY,
                name    TEXT NOT NULL,
                avatar  TEXT,
                faction TEXT
            );

            CREATE TABLE IF NOT EXISTS Friendship (
                player_1 TEXT NOT NULL REFERENCES Player(id) ON DELETE CASCADE,
                player_2 TEXT NOT NULL REFERENCES Player(id) ON DELETE CASCADE,
                PRIMARY KEY (player_1, player_2),
                CHECK (player_1 < player_2)
            );

            CREATE TABLE IF NOT EXISTS Challenge (
                challenge_id INTEGER PRIMARY KEY,
                player_1     TEXT NOT NULL REFERENCES Player(id) ON DELETE CASCADE,
                player_2     TEXT NOT NULL REFERENCES Player(id) ON DELETE CASCADE,
                winner       TEXT REFERENCES Player(id) ON DELETE SET NULL,
                host         TEXT REFERENCES Player(id),
                CHECK (player_1 <> player_2),
                CHECK (winner IS NULL OR winner IN (player_1, player_2))
            );
                                
            CREATE UNIQUE INDEX IF NOT EXISTS one_challenge_per_pair
            ON Challenge (
                MIN(player_1, player_2),
                MAX(player_1, player_2)
            );
        """)
        self.conn.commit()

    # Get player by ID; returns a dict or None.
    def get_player(self, player_id: int) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT id, name, avatar, faction FROM Player WHERE id = ?",
            (player_id,),
        ).fetchone()
        return dict(row) if row else None

    # Insert or update a player.
    def set_player(
        self, player_id: int, name: str,
        avatar: Optional[str] = None, faction: Optional[str] = None,
    ) -> None:
        self.conn.execute("""
            INSERT INTO Player (id, name, avatar, faction)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                avatar = excluded.avatar,
                faction = excluded.faction
        """, (player_id, name, avatar, faction))
        self.conn.commit()

    # Get mutual friends of a player.
    def get_friends(self, player_id: str) -> list[dict]:
        rows = self.conn.execute("""
            SELECT p.id, p.name, p.avatar, p.faction
            FROM Friendship f
            JOIN Player p ON p.id = CASE
                WHEN f.player_1 = ? THEN f.player_2
                ELSE f.player_1
            END
            WHERE f.player_1 = ? OR f.player_2 = ?
            ORDER BY p.id
        """, (player_id, player_id, player_id)).fetchall()
        return [dict(row) for row in rows]

    # Add a mutual friendship. Returns False if already friends.
    def add_friend(self, player_1: str, player_2: str) -> bool:
        if player_1 == player_2:
            raise ValueError("A player cannot be friends with themselves.")

        a, b = sorted((player_1, player_2))
        cursor = self.conn.execute("""
            INSERT OR IGNORE INTO Friendship (player_1, player_2)
            VALUES (?, ?)
        """, (a, b))
        self.conn.commit()
        return cursor.rowcount == 1

    # Create a challenge; winner is initially unset.
    def add_challenge(self, player_1: str, player_2: str) -> int:
        if player_1 == player_2:
            raise ValueError("A player cannot challenge themselves.")

        cursor = self.conn.execute("""
            INSERT INTO Challenge (player_1, player_2)
            VALUES (?, ?)
        """, (player_1, player_2))
        self.conn.commit()
        return cursor.lastrowid

    # Record a winner for an existing challenge.
    def set_challenge_winner(self, challenge_id: str, winner: str) -> None:
        cursor = self.conn.execute("""
            UPDATE Challenge
            SET winner = ?
            WHERE challenge_id = ?
              AND winner IS NULL
              AND ? IN (player_1, player_2)
        """, (winner, challenge_id, winner))
        self.conn.commit()

        if cursor.rowcount == 0:
            raise ValueError(
                "Challenge not found, already completed, or winner is not a participant."
            )

    # Returns challenge details and a "pending" or "completed" status.
    def get_challenge_status(self, challenge_id: int) -> Optional[dict]:
        row = self.conn.execute("""
            SELECT challenge_id, player_1, player_2, winner,
                   CASE WHEN winner IS NULL
                        THEN 'pending'
                        ELSE 'completed'
                   END AS status
            FROM Challenge
            WHERE challenge_id = ?
        """, (challenge_id,)).fetchone()
        return dict(row) if row else None

    def close(self) -> None:
        self.conn.close()


if __name__ == "__main__":
    db = PlayerDatabase()

    db.set_player(1, "Ari", avatar="ari.png", faction="North")
    db.set_player(2, "Bo", faction="South")

    db.add_friend(1, 2)
    print("Friends:", db.get_friends(1))

    challenge_id = db.add_challenge(1, 2)
    print("Challenge:", db.get_challenge_status(challenge_id))

    db.set_challenge_winner(challenge_id, winner=1)
    print("Updated challenge:", db.get_challenge_status(challenge_id))

    db.close()
