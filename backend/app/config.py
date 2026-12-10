import os
from dotenv import load_dotenv
load_dotenv()
SUPABASE_URL=os.getenv("SUPABASE_URL","").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY=os.getenv("SUPABASE_SERVICE_ROLE_KEY","")
FRONTEND_ORIGIN=os.getenv("FRONTEND_ORIGIN","*")
ADZUNA_APP_ID=os.getenv("ADZUNA_APP_ID","")
ADZUNA_APP_KEY=os.getenv("ADZUNA_APP_KEY","")
