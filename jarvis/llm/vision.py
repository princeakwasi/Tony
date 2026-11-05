"""Send an image + question to the `vision` role."""
from __future__ import annotations

import base64
import io

MAX_SIDE = 1568  # larger images cost tokens/RAM without helping small vision models


def prepare_image(data: bytes, max_side: int = MAX_SIDE) -> tuple[bytes, str]:
    """Downscale and re-encode as JPEG. Returns (bytes, mime)."""
    from PIL import Image

    img = Image.open(io.BytesIO(data))
    img = img.convert("RGB")
    img.thumbnail((max_side, max_side))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=85)
    return out.getvalue(), "image/jpeg"


def ask_vision(router, question: str, image: bytes) -> str:
    data, mime = prepare_image(image)
    url = f"data:{mime};base64,{base64.b64encode(data).decode()}"
    msg = router.chat("vision", [{"role": "user", "content": [
        {"type": "text", "text": question},
        {"type": "image_url", "image_url": {"url": url}},
    ]}], temperature=0.2)
    return msg.content.strip()


def vision_target(router) -> str:
    chain = router.describe().get("vision") or []
    return chain[0] if chain else "(no vision model configured)"
