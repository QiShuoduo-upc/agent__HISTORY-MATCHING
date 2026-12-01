"""集中放置路径和运行配置；不把密钥写进代码或运行记录。"""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=False)
load_dotenv(ROOT / ".env.local", override=False)


@dataclass(frozen=True)
class Settings:
    """界面和命令行共用这些设置。"""

    output_root: Path = ROOT / "outputs" / "opm_agent"
    wsl_distribution: str = os.getenv("OPM_WSL_DISTRIBUTION", "Ubuntu")
    flow_executable: str = os.getenv("OPM_FLOW_EXECUTABLE", "flow")
    timeout_seconds: int = 300
    model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-flash")


def get_api_key() -> str:
    # 不读取旧助手的 OPENAI_API_KEY，避免误用其他服务的密钥。
    return os.getenv("DEEPSEEK_API_KEY", "").strip()
