-- SELECT-only role for the mcp-server container (audit F-11). Fork-only.
--
-- Run by the `db-roles` service in deploy/docker-compose.selfhost.yml as the
-- owner of the tables, after every `alembic upgrade head`. Safe to repeat:
-- each run re-asserts the role's attributes, password and grants, so a table
-- added by a later migration is covered even if it was created before the
-- default privileges below existed.
--
-- psql variables: ro_user (role name), ro_pw (its password).

-- Create the role on the first run only.
SELECT format('CREATE ROLE %I LOGIN', :'ro_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'ro_user')
\gexec

-- Re-asserted every run: no superuser, no role/database creation, no row
-- security bypass, and every transaction read-only by default as a second
-- lock behind the missing write grants.
ALTER ROLE :"ro_user" WITH LOGIN PASSWORD :'ro_pw'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT
  CONNECTION LIMIT 20;
ALTER ROLE :"ro_user" SET default_transaction_read_only = on;

-- Nothing from PUBLIC: the role gets exactly what is granted below.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM :"ro_user";
GRANT CONNECT ON DATABASE securo TO :"ro_user";
GRANT USAGE ON SCHEMA public TO :"ro_user";

-- Reads on every table that exists now ...
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM :"ro_user";
GRANT SELECT ON ALL TABLES IN SCHEMA public TO :"ro_user";
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM :"ro_user";
-- ... and on every table the owner (the migrate job) creates later.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
  GRANT SELECT ON TABLES TO :"ro_user";

-- Neither caller authentication nor built-in tools need the app's key
-- store or workspace MCP server credentials. Manual server URLs can
-- contain credentials in plain text. Guard both tables for older schemas.
SELECT format('REVOKE ALL ON TABLE public.%I FROM %I', name, :'ro_user')
FROM (VALUES ('instance_secrets'), ('agent_mcp_servers')) AS private_tables(name)
WHERE to_regclass(format('public.%I', name)) IS NOT NULL
\gexec
