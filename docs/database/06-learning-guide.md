# Step 3.4 · Verify PostgreSQL from VS Code

The dashboard checks the hosted database. A separate Python probe checks the path from this laptop through the driver, pooler, TLS and login. The probe uses one NullPool connection and skips application settings sources, including .env.

## Optional cross-check in Supabase SQL Editor

Open a new query and run only these read-only statements. A distance of zero confirms that identical nonzero vectors match. This does not test RLS or retrieval quality.

```sql
SELECT current_database() AS database_name, current_user AS sql_editor_role,
       e.extversion AS vector_version, n.nspname AS vector_schema
FROM pg_extension AS e JOIN pg_namespace AS n ON n.oid = e.extnamespace
WHERE e.extname = 'vector';

SELECT '[1,0]'::extensions.vector OPERATOR(extensions.<=>)
       '[1,0]'::extensions.vector AS cosine_distance;
```

If the extension is in a different schema, verify the project and schema before running the second statement. The editor and application roles can differ.

## Manual check in CMD

In VS Code select Command Prompt for a new terminal.

```bat
cd /d "%USERPROFILE%\Downloads\DocuMind-AI"
call .venv\Scripts\activate.bat
where python
python -m pip check
python -m scripts.check_database
echo %ERRORLEVEL%
```

1. Enter the session pooler DNS host from Connect, without a URL scheme. Press Enter for port 5432 and database postgres, or supply the values shown in Connect.
2. Enter the complete pooler username, then type the database password at the hidden prompt. Enter special characters literally. Never put credentials in commands, screenshots or chat.
3. Enter the path to the trusted root CA certificate file. Keep TLS hostname verification enabled.

Exit code 0 requires every check and cleanup to succeed. The probe requests a read-only transaction and checks that mode before SELECT 1. It reports the numeric server version, compares the database with your input and checks that the current role is nonempty. It suppresses database and role names because pooler logins can differ from SQL roles. It reports pgvector version and schema, then checks zero cosine distance for identical synthetic vectors using the discovered schema. It rolls back and disposes the engine even after a failed check. A FAIL or interrupted prompt returns 1. No extensions or tables are created. Success does not establish runtime grants or tenant isolation.

| Symptom | First check |
|---|---|
| Missing driver | Check where python points and verify the Psycopg 3 package in that interpreter |
| DNS failure or timeout | Verify exact session pooler hostname, active project and outbound network |
| Login rejected | Use the pooler's complete username and database password, distinct from the API key |
| Certificate failure | Verify DNS hostname and trusted CA path. Keep verification enabled |
| Permission denied | Review schema usage and role grants. Do not elevate the runtime account |
| No vector row | Check the project and extension installation |

[Supabase connections](https://supabase.com/docs/guides/database/connecting-to-postgres) · [Psycopg installation](https://www.psycopg.org/psycopg3/docs/basic/install.html) · [pgvector](https://github.com/pgvector/pgvector)
