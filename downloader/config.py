import os
from dotenv import load_dotenv

# Load environment variables from .env
dotenv_path = '/app/.env'
load_dotenv(dotenv_path)

API_ID = int(os.getenv('API_ID', '0'))
API_HASH = os.getenv('API_HASH', '')
PHONE = os.getenv('PHONE', '')
CHAT_ID = os.getenv('CHAT_ID', 'me')  # Default 'me (Saved Messages)'
USE_IPV6 = os.getenv('USE_IPV6', '').lower() == 'true'

DOWNLOAD_DIR = '/app/downloads'
SESSION_PATH_DIR = '/app/session'
PROGRESS_LOG_INTERVAL = 60
SYSTEM_NAME = "ADM System"