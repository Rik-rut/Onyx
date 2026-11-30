"""Seed one completed track row (no recorded cover) for the pre-fix (b) shot."""
import sqlite3

conn = sqlite3.connect(".cache/arr/arr.db", timeout=15)
conn.execute("PRAGMA busy_timeout=15000")
row = conn.execute(
    "SELECT match_key, title, artist FROM music_watch_tracks "
    "WHERE watch_id=3 ORDER BY order_index LIMIT 1"
).fetchone()
print("seeding row:", row)
conn.execute(
    "UPDATE music_watch_tracks SET state='completed', "
    "path='ADÉLA/PRIMA/01 - Nicole Kidman.webm', downloaded=1 "
    "WHERE watch_id=3 AND match_key=?",
    (row[0],),
)
conn.commit()
count = conn.execute(
    "SELECT count(*) FROM music_watch_tracks WHERE watch_id=3 AND state='completed'"
).fetchone()[0]
print("completed rows:", count)
conn.close()
