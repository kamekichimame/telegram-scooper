import os
import shlex
from pathlib import Path
from dotenv import load_dotenv

# Data directories live under /app in the container. Outside of it they default to
# the repository root, so the app can be run locally without any extra setup.
# DATA_DIR and every *_DIR below can be overridden with an environment variable.
_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_DATA_DIR = '/app' if os.path.isdir('/app') else str(_REPO_ROOT)

# The location of the .env file itself is the one thing that cannot come from .env
DOTENV_PATH = os.getenv('DOTENV_PATH') or os.path.join(
    os.getenv('DATA_DIR', _DEFAULT_DATA_DIR), '.env')
DOTENV_LOADED = load_dotenv(DOTENV_PATH)

API_ID = int(os.getenv('API_ID', '0'))
API_HASH = os.getenv('API_HASH', '')
PHONE = os.getenv('PHONE', '')
CHAT_ID = os.getenv('CHAT_ID', 'me')  # Default 'me (Saved Messages)'
USE_IPV6 = os.getenv('USE_IPV6', '').lower() == 'true'

# Every duration is expressed in minutes
SCAN_INTERVAL_DURATION = int(os.getenv('SCAN_INTERVAL_DURATION', '10'))
SCAN_RANGE_DURATION = int(os.getenv('SCAN_RANGE_DURATION', '7200'))        # 5 days
RETRY_INTERVAL_DURATION = int(os.getenv('RETRY_INTERVAL_DURATION', '10'))
RETRY_GIVEUP_DURATION = int(os.getenv('RETRY_GIVEUP_DURATION', '2880'))    # 2 days
STATE_RETENTION_DURATION = int(os.getenv('STATE_RETENTION_DURATION', '0'))  # 0 = keep forever

# Download retry / resume tuning
DOWNLOAD_CONCURRENCY = int(os.getenv('DOWNLOAD_CONCURRENCY', '3'))
DOWNLOAD_MAX_RETRIES = int(os.getenv('DOWNLOAD_MAX_RETRIES', '3'))
DOWNLOAD_RETRY_BASE_DELAY = int(os.getenv('DOWNLOAD_RETRY_BASE_DELAY', '5'))

# Zero padding of the destination-chat message id used as the filename prefix (0 disables it)
FILENAME_ID_PAD = int(os.getenv('FILENAME_ID_PAD', '9'))

DATA_DIR = os.getenv('DATA_DIR', _DEFAULT_DATA_DIR)
DOWNLOAD_DIR = os.getenv('DOWNLOAD_DIR', os.path.join(DATA_DIR, 'downloads'))
STAGING_DIR = os.getenv('STAGING_DIR', os.path.join(DATA_DIR, 'staging'))
SESSION_PATH_DIR = os.getenv('SESSION_PATH_DIR', os.path.join(DATA_DIR, 'session'))
STATE_PATH_DIR = os.getenv('STATE_PATH_DIR', os.path.join(DATA_DIR, 'state'))

# rclone / rclone crypt settings (leave RCLONE_REMOTE empty to save locally to DOWNLOAD_DIR)
RCLONE_REMOTE = os.getenv('RCLONE_REMOTE', '').strip().rstrip('/')
RCLONE_CONFIG = os.getenv('RCLONE_CONFIG', os.path.join(DATA_DIR, 'rclone', 'rclone.conf'))
RCLONE_TRANSFERS = int(os.getenv('RCLONE_TRANSFERS', '2'))
RCLONE_EXTRA_ARGS = shlex.split(os.getenv('RCLONE_EXTRA_ARGS', ''))
RCLONE_SERVE_PORT = int(os.getenv('RCLONE_SERVE_PORT', '8081'))

# Periodic remote/local storage sync to prune DB entries for externally deleted files
REMOTE_SYNC_INTERVAL_DURATION = int(os.getenv('REMOTE_SYNC_INTERVAL_DURATION', '60'))  # 0 = disabled
REMOTE_SYNC_GRACE_DURATION = int(os.getenv('REMOTE_SYNC_GRACE_DURATION', '5'))
REMOTE_SYNC_SAFETY_THRESHOLD = float(os.getenv('REMOTE_SYNC_SAFETY_THRESHOLD', '0.5'))

# WebUI settings (no built-in auth; place behind Authelia / reverse proxy)
WEBUI_ENABLED = os.getenv('WEBUI_ENABLED', 'true').lower() == 'true'
WEBUI_HOST = os.getenv('WEBUI_HOST', '0.0.0.0')
WEBUI_PORT = int(os.getenv('WEBUI_PORT', '8080'))
WEBUI_ONLY = os.getenv('WEBUI_ONLY', 'false').lower() == 'true'

PROGRESS_LOG_INTERVAL = 60
MESSAGE_PREFIX = os.getenv('MESSAGE_PREFIX', 'System').strip()
