"""Generate the ETL agent graph image in the shared images directory."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents.etl_analyst import etl_analyst

image_dir = ROOT / "images"
image_dir.mkdir(parents=True, exist_ok=True)
image_data = etl_analyst.get_graph().draw_mermaid_png()
(image_dir / "etl_analyst_graph.png").write_bytes(image_data)

