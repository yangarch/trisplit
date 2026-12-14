-- Unknown measurements remain visible but cannot acquire a comparable pace.
select activity_id
from {{ ref('mart_activity_feed') }}
where sport = 'swimming'
  and swim_measurement_status in ('unverified', 'invalid')
  and pace_s_per_100m is not null
union all
select activity_id
from {{ ref('stg_activities') }}
where sport = 'swimming'
  and (swim_measurement_status is null
       or swim_measurement_status not in ('rest_separated','rest_included','unverified','invalid')
       or (swim_measurement_status in ('rest_separated','rest_included')
           and (swim_measurement_rule_id is null or swim_measurement_rule_version is null)))
