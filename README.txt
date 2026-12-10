# CV Job Finder: profession-independent matching update

## Files to replace
- `backend/app/main.py`
- `backend/app/services/job_engine.py`

Keep the same folder structure in the GitHub repository.

## What changed
- Removed the default `Data Analyst` search title. Searches require the user's own saved target titles.
- Remote sources are queried for each entered title (up to five).
- Occupational terms such as analyst, engineer, accountant, developer and manager are no longer removed as stopwords.
- Added a dynamic, explainable assessment using preferred title, profile skills, qualifications/certifications, stated experience requirements, and preferred industries.
- Added conservative relevance gates without hardcoding any profession.
- Location, work arrangement, employment type and salary are eligibility filters, not suitability points.
- Salary is only compared when the listing provides a salary in the same currency as the user's preference. Unknown or mismatched currencies are not compared.
- Previous saved results are not deleted when a search returns no relevant jobs or when a result write fails.
- Removed silent exception swallowing when saving jobs; failures are logged and returned as an API error.

## Important limitations
- The job sources do not consistently provide candidate-country eligibility, salary currency, qualifications, experience requirements, or industry metadata.
- Missing information is treated as unknown, not as proof of eligibility or a perfect suitability match.
- The scoring method is deterministic keyword-based matching, not semantic AI. It should be evaluated against sample profiles from different occupations before public release.
- The database schema is intentionally unchanged. The existing `saved_jobs` columns are used; detailed explanation strings are not stored because the current schema has not been provided.
- The existing Supabase `on_conflict="user_id,source,external_id"` constraint must exist, as in the current implementation.
- The stale-result cleanup assumes `saved_jobs.id` is the row identifier and `source`/`external_id` identify a job, consistent with the current code's upsert key.

## Deployment
1. Replace the two files in GitHub.
2. Commit both changes to `main`.
3. Confirm Render deploys the latest commit.
4. Test with at least three unrelated profile/job-title combinations.
5. Check Render logs if a provider fails or saving returns an error.

No database migration or frontend change is required for this update.
