from dataclasses import dataclass, field
import os
from pathlib import Path


@dataclass(frozen=True)
class ModelSettings:
    mode: str
    model: str
    api_key: str = field(repr=False)
    planning_model: str = "deepseek-flash"

    @classmethod
    def from_environment(cls):
        mode = os.getenv("DISCUSSION_AGENT_MODE", "simulation").strip().lower()
        if mode not in ("simulation", "real", "off"):
            raise ValueError("DISCUSSION_AGENT_MODE must be simulation, real, or off")
        return cls(
            mode=mode,
            model=os.getenv("DISCUSSION_MODEL", "deepseek-flash").strip(),
            api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
            planning_model=os.getenv("FLOWSTUDIO_PM_MODEL", "deepseek-flash").strip() or "deepseek-flash",
        )

    def discussion_provider(self, *, max_tokens: int = 8192):
        from backend.roles.provider import DeepSeekProvider
        return DeepSeekProvider(api_key=self.api_key, model=self.model, max_tokens=max_tokens)


@dataclass(frozen=True)
class Settings:
    db_path: Path
    models: ModelSettings = field(repr=False)

    @classmethod
    def from_environment(cls, db_path: str | Path | None = None):
        default_db = Path(__file__).resolve().parents[1] / ".data" / "discussions.sqlite3"
        return cls(Path(db_path or os.getenv("DISCUSSION_DB", str(default_db))), ModelSettings.from_environment())
