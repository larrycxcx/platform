-- Exact row count of every table, to compare a restored backup with its source.
select schemaname || '.' || relname || ' ' ||
       (xpath('/row/c/text()',
              query_to_xml(format('select count(*) as c from %I.%I', schemaname, relname),
                           false, true, '')))[1]::text
from pg_stat_user_tables
order by schemaname, relname;
