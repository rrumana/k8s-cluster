-- Link the existing owner without recreating users, projects or credentials.
-- Subject and issuer are pinned; do not match arbitrary users by email.
BEGIN;
LOCK TABLE harbor_user IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE oidc_user IN SHARE ROW EXCLUSIVE MODE;
DO $link$
DECLARE
    expected_subiss text := 'c582b58e-fc7d-446e-9a18-7c75d97c8801https://auth.rcrumana.xyz/application/o/harbor/';
BEGIN
    IF (SELECT count(*) FROM harbor_user WHERE user_id=1 AND username='admin' AND sysadmin_flag=true AND deleted=false) <> 1 THEN
        RAISE EXCEPTION 'Refusing to link an unexpected or inactive Harbor administrator';
    END IF;
    IF EXISTS (SELECT 1 FROM oidc_user WHERE user_id=1 AND subiss IS DISTINCT FROM expected_subiss)
       OR EXISTS (SELECT 1 FROM oidc_user WHERE subiss=expected_subiss AND user_id IS DISTINCT FROM 1)
       OR (SELECT count(*) FROM oidc_user WHERE user_id=1) > 1 THEN
        RAISE EXCEPTION 'Refusing to replace or steal an existing Harbor OIDC identity';
    END IF;
    INSERT INTO oidc_user (user_id, secret, subiss, token)
        SELECT 1, '', expected_subiss, ''
        WHERE NOT EXISTS (SELECT 1 FROM oidc_user WHERE user_id=1 AND subiss=expected_subiss);
END
$link$;
COMMIT;
SELECT 'Existing Harbor administrator ID 1 is linked to the pinned Authentik subject.';
