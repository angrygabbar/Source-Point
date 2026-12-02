import os
from datetime import timedelta
from celery.schedules import crontab

class Config:
    """Base configuration."""
    SECRET_KEY = os.environ.get('SECRET_KEY', 'dev_key_change_in_prod')
    WEALTH_MANAGER_SSO_SECRET = os.environ.get('WEALTH_MANAGER_SSO_SECRET')
    WEALTH_MANAGER_API_URL = os.environ.get('WEALTH_MANAGER_API_URL')
    WEALTH_MANAGER_FRONTEND_URL = os.environ.get('WEALTH_MANAGER_FRONTEND_URL')
    COINBACK_SSO_SECRET = os.environ.get('COINBACK_SSO_SECRET')
    COINBACK_API_URL = os.environ.get('COINBACK_API_URL')
    COINBACK_FRONTEND_URL = os.environ.get('COINBACK_FRONTEND_URL')
    INSTITUTE_FRONTEND_URL = os.environ.get('INSTITUTE_FRONTEND_URL')
    INSTITUTE_API_URL = os.environ.get('INSTITUTE_API_URL')
    INSTITUTE_SSO_SECRET = os.environ.get('INSTITUTE_SSO_SECRET')
    STOCK_AI_URL = os.environ.get('STOCK_AI_URL')
    STOCK_AI_SSO_SECRET = os.environ.get('STOCK_AI_SSO_SECRET')
    ECOMMERCE_API_URL = os.environ.get('ECOMMERCE_API_URL')
    ECOMMERCE_CUSTOMER_PORTAL_URL = os.environ.get('ECOMMERCE_CUSTOMER_PORTAL_URL')
    ECOMMERCE_SELLER_PORTAL_URL = os.environ.get('ECOMMERCE_SELLER_PORTAL_URL')
    ECOMMERCE_OPS_PORTAL_URL = os.environ.get('ECOMMERCE_OPS_PORTAL_URL')
    ECOMMERCE_KEYCLOAK_URL = os.environ.get('ECOMMERCE_KEYCLOAK_URL')
    ECOMMERCE_PUBLIC_BASE_URL = os.environ.get('COMMERCE_PUBLIC_BASE_URL')
    ECOMMERCE_PORTAL_CLIENT_ID = os.environ.get('COMMERCE_PORTAL_CLIENT_ID', 'sourcepoint-portal')
    ECOMMERCE_SSO_SECRET = os.environ.get('COMMERCE_SSO_SECRET')
    ASSET_MANAGEMENT_API_URL = os.environ.get('ASSET_MANAGEMENT_API_URL', '')
    ASSET_MANAGEMENT_SSO_SECRET = os.environ.get('ASSET_MANAGEMENT_SSO_SECRET', '')
    FINANCE_PUBLIC_URL = os.environ.get('FINANCE_PUBLIC_URL', '')
    FINANCE_SSO_SECRET = os.environ.get('FINANCE_SSO_SECRET', '')
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=30)
    
    # Uploads
    UPLOAD_FOLDER = os.path.join('static', 'resumes')
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024
    
    # --- REDIS & CELERY CONFIGURATION ---
    CACHE_TYPE = 'RedisCache'
    REDIS_URL = os.environ.get('REDIS_URL', 'redis://redis:6379/0')
    
    # FIX FOR FLASK-LIMITER IN-MEMORY WARNING:
    RATELIMIT_STORAGE_URI = REDIS_URL
    
    CACHE_REDIS_URL = REDIS_URL
    CACHE_DEFAULT_TIMEOUT = 300
    CACHE_THRESHOLD = 500
    # Fail-fast if Redis is unreachable — prevents slow page loads
    CACHE_OPTIONS = {
        'socket_connect_timeout': 0.5,  # fail in 500ms if Redis unreachable
        'socket_timeout': 0.5,           # fail in 500ms waiting for response
    }

    # Celery Configuration
    CELERY_BROKER_URL = REDIS_URL
    CELERY_RESULT_BACKEND = REDIS_URL
    
    # Timezone: India Standard Time
    CELERY_TIMEZONE = 'Asia/Kolkata'
    
    # RedBeat Configuration (Redis-based scheduler)
    CELERY_BEAT_SCHEDULER = 'redbeat.RedBeatScheduler'
    CELERY_REDBEAT_REDIS_URL = REDIS_URL

    # --- SCHEDULED TASKS (Celery Beat) ---
    CELERY_BEAT_SCHEDULE = {
        # 1. Invoice Reminders (9 AM & 5 PM IST)
        'send-invoice-reminders-twice-daily': {
            'task': 'worker.send_invoice_reminders_task',
            'schedule': crontab(hour='9,17', minute=0),
        },
        # 2. Finance EMI Reminders (9 AM IST on the first day of each month)
        # Keep the existing schedule key so RedBeat updates its stored entry in place.
        'send-emi-reminders-daily': {
            'task': 'worker.process_emi_reminders_task',
            'schedule': crontab(day_of_month=1, hour=9, minute=0),
        },
        # 3. NEW: Hiring Event Checks (Every 15 Minutes)
        # Checks for upcoming tests (2hr reminder) AND expired tests (auto-complete)
        'check-hiring-events': {
            'task': 'worker.check_hiring_events_task',
            'schedule': crontab(minute='*/15'),
        },
        # 4. Admin Pending Invoices Digest (8 AM IST Daily)
        'admin-pending-invoices-digest': {
            'task': 'worker.notify_admin_pending_invoices_task',
            'schedule': crontab(hour=8, minute=0),
        },
        # 5. Admin Inventory Digest (8:30 AM IST Daily)
        'admin-inventory-digest': {
            'task': 'worker.notify_admin_inventory_digest_task',
            'schedule': crontab(hour=8, minute=30),
        },
        # 6. Seller Inventory Digests (9 AM IST Daily)
        'seller-inventory-digests': {
            'task': 'worker.notify_sellers_inventory_digest_task',
            'schedule': crontab(hour=9, minute=0),
        },
        # 7. Technology News Fetch (Every 30 Minutes)
        'fetch-tech-news': {
            'task': 'worker.fetch_news_task',
            'schedule': crontab(minute='*/30'),
        },
        # 8. Technology Newsletter Digest (8 AM & 6 PM IST — only if new articles exist)
        'send-newsletter-digest': {
            'task': 'worker.send_newsletter_digest_task',
            'schedule': crontab(hour='8,18', minute=0),
        },
        # 9. News Cleanup — Delete articles older than 30 days (Midnight IST)
        'cleanup-old-news': {
            'task': 'worker.cleanup_old_news_task',
            'schedule': crontab(hour=0, minute=0),
        },
        # 10. Server Health Check — Every 2 hours
        'server-health-check': {
            'task': 'worker.server_health_check_task',
            'schedule': crontab(minute=0, hour='*/2'),
        },
        # 11. Daily Morning SuperCoins Summary + PDF Statement (8:00 AM IST Daily)
        'daily-superscoins-balance-reminder': {
            'task': 'worker.send_daily_superscoins_balance_reminder_task',
            'schedule': crontab(hour=8, minute=0),
        },
    }

    # --- DATABASE POOLING OPTIMIZATION ---
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 280,
        "pool_size": 20,
        "max_overflow": 10,
        "pool_timeout": 30
    }
    
    # --- GOOGLE CALENDAR API ---
    GOOGLE_CALENDAR_CREDENTIALS_FILE = os.environ.get('GOOGLE_CALENDAR_CREDENTIALS_FILE', 'credentials.json')
    GOOGLE_CALENDAR_ID = os.environ.get('GOOGLE_CALENDAR_ID', 'primary')
    GOOGLE_CALENDAR_TIMEZONE = os.environ.get('GOOGLE_CALENDAR_TIMEZONE', 'Asia/Kolkata')
    
    @classmethod
    def init_app(cls, app):
        pass

class DevelopmentConfig(Config):
    """Development configuration."""
    DEBUG = True
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL', 'sqlite:///site.db')

class ProductionConfig(Config):
    """Production configuration."""
    DEBUG = False
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL')
    
    @classmethod
    def init_app(cls, app):
        Config.init_app(app)
        if not os.environ.get('SECRET_KEY'):
             print("WARNING: SECRET_KEY is not set in Production environment!")

class TestingConfig(Config):
    """Testing configuration."""
    TESTING = True
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
    WTF_CSRF_ENABLED = False
