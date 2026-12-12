import os
from datetime import timedelta
from dotenv import load_dotenv

# Locate and read .env
load_dotenv()

'''
Configuration Class: Extracts sensitive data from system ennvironment. Used to isolate
system settings from logical operations
'''
class Config:

    # Secure token used by Flask to encrypt server-side session cookies
    SECRET_KEY = os.environ.get('SECRET_KEY', 'default_fallback_secret_key')

    # Database address, read from .env
    DATABASE_URL = os.environ.get('DATABASE_URL')

    # Limits active session longevity (applies because login sets session.permanent = True)
    PERMANENT_SESSION_LIFETIME = timedelta(days=7)