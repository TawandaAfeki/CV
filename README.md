# CV Job Finder
Multi-user job finder MVP using React, Supabase and FastAPI.

## Architecture
GitHub Pages hosts the frontend. Railway hosts the Python API. Supabase provides login, PostgreSQL and private CV storage. Each user's data is isolated by user ID and database Row Level Security.

## Setup
1. Create a Supabase project and enable Email authentication.
2. Disable public sign-ups for invitation-only access.
3. Run `supabase/schema.sql` in the Supabase SQL editor.
4. Copy `backend/.env.example` to `backend/.env`; fill in the Supabase URL, service-role key and JWT secret.
5. Copy `frontend/.env.example` to `frontend/.env`; fill in the Supabase URL, anon key and backend URL.
6. Backend: `cd backend`, create/activate a virtual environment, `pip install -r requirements.txt`, then `uvicorn app.main:app --reload`.
7. Frontend: `cd frontend`, `npm install`, then `npm run dev`.

## First administrator
Create your first account through Supabase Auth. Then run:
```sql
update auth.users
set raw_app_meta_data = coalesce(raw_app_meta_data, '{}'::jsonb) || '{"role":"admin"}'::jsonb
where email = 'YOUR_EMAIL';
```
Sign out and sign back in to refresh the role claim.

## Deployment
Backend: deploy the `backend` folder to Railway. Start command:
`uvicorn app.main:app --host 0.0.0.0 --port $PORT`
Set the backend variables from `.env.example`.

Frontend: enable GitHub Pages with GitHub Actions. Add repository secrets:
`VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`, `VITE_API_BASE_URL`.
If using a GitHub project page, change `base: '/'` in `frontend/vite.config.ts` to `base: '/REPOSITORY_NAME/'`.

Configure Supabase Auth redirect URLs for your deployed site. Configure SMTP/email delivery before inviting real users.

## Included MVP
Login, logout, password reset, persistent candidate profile and job preferences, private PDF CV upload, job collection (Adzuna optional, Remotive and Jobicy), basic keyword match scoring, saved job results, Word CV export, admin invitations and user suspension/reactivation.

## Important
The job matching function is a transparent keyword baseline. Your existing Ollama ranker and tailored-CV scripts were not supplied with this request, so they are not copied into this repository. Integrate them in `backend/app/services/job_engine.py` when ready. The Word export uses existing profile content and does not invent work history. Review generated CVs.

Keep the Supabase service-role key and JWT secret on the backend only. This is an MVP foundation, not yet a fully audited commercial service. Review privacy, data retention, provider terms, rate limits and hosting costs before inviting real users.
