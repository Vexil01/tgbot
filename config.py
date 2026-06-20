import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_IDS_RAW = os.getenv("ADMIN_IDS", "")
ADMIN_IDS = [int(x.strip()) for x in ADMIN_IDS_RAW.split(",") if x.strip()] if ADMIN_IDS_RAW else []

# Обратная совместимость с ADMIN_ID
ADMIN_ID_OLD = os.getenv("ADMIN_ID")
if ADMIN_ID_OLD:
    try:
        old_id = int(ADMIN_ID_OLD)
        if old_id not in ADMIN_IDS:
            ADMIN_IDS.append(old_id)
    except:
        pass

# Базовый URL для API (по умолчанию api-api.ru)
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api-api.ru/v1")

# Резервный номер карты (используется только при первой инициализации БД)
BANK_CARD_FALLBACK = os.getenv("BANK_CARD", "2200 1546 8681 6124")