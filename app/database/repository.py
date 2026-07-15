from __future__ import annotations

from pathlib import Path
from typing import Iterable

import pandas as pd

from app.config import settings


class TravelRepository:
    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or settings.generated_dir

    def path(self, name: str) -> Path:
        return self.data_dir / f"{name}.csv"

    def load(self, name: str) -> pd.DataFrame:
        file_path = self.path(name)
        if not file_path.exists():
            raise FileNotFoundError(f"Thiếu {file_path}. Hãy chạy `python -m app.modules.dataset_generator` trước.")
        return pd.read_csv(file_path)

    def save(self, name: str, rows: Iterable[dict]) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        frame = pd.DataFrame(list(rows))
        file_path = self.path(name)
        frame.to_csv(file_path, index=False)
        return file_path

    def save_frame(self, name: str, frame: pd.DataFrame) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        file_path = self.path(name)
        frame.to_csv(file_path, index=False)
        return file_path

    def append_row(self, name: str, row: dict) -> Path:
        """Ghi nối một dòng vào CSV (tạo file kèm header nếu chưa có)."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        file_path = self.path(name)
        new_frame = pd.DataFrame([row])
        if file_path.exists():
            existing = pd.read_csv(file_path)
            combined = pd.concat([existing, new_frame], ignore_index=True)
        else:
            combined = new_frame
        combined.to_csv(file_path, index=False)
        return file_path

    def update_user_preferences(
        self,
        user_id: int,
        add_likes: Iterable[str] | None = None,
        add_dislikes: Iterable[str] | None = None,
    ) -> dict[str, list[str]]:
        """Merge new like/dislike keywords into a user's row in users.csv.

        Keywords are stored pipe-separated, lowercased and de-duplicated while
        preserving order. Returns the resulting like/dislike lists for the user.
        """
        users = self.load("users")
        if "user_id" not in users.columns:
            raise ValueError("users.csv thiếu cột user_id.")
        mask = users.user_id == user_id
        if not mask.any():
            raise ValueError(f"Không tìm thấy user_id={user_id} trong users.csv.")

        def _merge(existing: object, additions: Iterable[str] | None) -> str:
            current = [item for item in str(existing or "").split("|") if item and item != "nan"]
            merged: list[str] = list(current)
            for raw in additions or []:
                keyword = str(raw).strip().lower()
                if keyword and keyword not in merged:
                    merged.append(keyword)
            return "|".join(merged)

        index = users[mask].index[0]
        new_pref = _merge(users.at[index, "preferences"], add_likes)
        new_dis = _merge(users.at[index, "dislikes"], add_dislikes)
        users.at[index, "preferences"] = new_pref
        users.at[index, "dislikes"] = new_dis
        self.save_frame("users", users)
        return {
            "preferences": [item for item in new_pref.split("|") if item],
            "dislikes": [item for item in new_dis.split("|") if item],
        }
