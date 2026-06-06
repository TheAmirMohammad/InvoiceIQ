from .config import Settings, get_settings
from .db import init_db, make_engine
from .extractor import make_adapter
from .pipeline import Ctx
from .storage import load_cipher, make_storage
from .textextract import TesseractOcr


def build_ctx(s: Settings | None = None, ocr=None, model=None) -> Ctx:  # type: ignore[no-untyped-def]
    s = s or get_settings()
    eng = make_engine(s.database_url)
    init_db(eng)
    return Ctx(s, eng, make_storage(s), load_cipher(s), model or make_adapter(s), ocr or TesseractOcr())
