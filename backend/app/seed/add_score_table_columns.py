"""Adds the columns that retailer_assessment_scores gained after its first release.

Run once per database, from the backend folder, after the app has started (it creates the table):

    python -m app.seed.add_score_table_columns

Safe to run again: each column is only added when it is missing. Nothing is deleted.
"""
from sqlalchemy import text

from ..db import engine

COLUMNS = [
    "ALTER TABLE retailer_assessment_scores ADD COLUMN IF NOT EXISTS flags JSONB DEFAULT '[]'",
    "ALTER TABLE retailer_assessment_scores ADD COLUMN IF NOT EXISTS has_comparison BOOLEAN DEFAULT false",
]


def main() -> None:
    with engine.begin() as conn:
        for stmt in COLUMNS:
            conn.execute(text(stmt))
    print("retailer_assessment_scores columns are up to date")


if __name__ == "__main__":
    main()
