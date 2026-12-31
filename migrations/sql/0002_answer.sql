-- Read the COMPLETE citation set for an owned assistant message. Only the
-- chunk side of the left join is subject to document visibility filtering.
CREATE FUNCTION documind.readable_answer(answer_id uuid)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $answer$
    SELECT EXISTS (
        SELECT 1
        FROM documind.messages AS m
        JOIN documind.conversations AS c
          ON (c.organization_id, c.id) = (m.organization_id, m.conversation_id)
        JOIN documind.organizations AS o ON o.id = c.organization_id
        JOIN documind.citations AS s
          ON (s.organization_id, s.message_id) = (m.organization_id, m.id)
        LEFT JOIN documind.document_chunks AS k
          ON (k.organization_id, k.id) = (s.organization_id, s.chunk_id)
        WHERE m.id = answer_id AND m.role = 'assistant'
        GROUP BY m.id
        HAVING pg_catalog.count(*) = pg_catalog.max(s.ordinal)
           AND pg_catalog.bool_and(CASE WHEN s.chunk_id IS NULL THEN o.allow_web
                                       ELSE k.id IS NOT NULL END)
    )
$answer$;
