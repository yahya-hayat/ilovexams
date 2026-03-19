import os
from dotenv import load_dotenv

load_dotenv()

API_URL = os.getenv("API_URL", "http://localhost:11434/v1/chat/completions")
API_KEY = os.getenv("API_KEY", "")
MODEL = os.getenv("MODEL", "qwen3.5:9b")
SYSTEM_PROMPT = os.getenv("SYSTEM_PROMPT", "Answer concisely and directly. No preamble.")
NAMESPACE = "ilovexams"
