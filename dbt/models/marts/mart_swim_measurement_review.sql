-- Preserved records requiring measurement review; never delete the source activity.
select
    activity_id, start_date_key, device_name, collection_source,
    swim_measurement_status, swim_measurement_rule_id, swim_measurement_rule_version,
    distance_km, moving_time, elapsed_time
from {{ ref('stg_activities') }}
where sport = 'swimming'
  and swim_measurement_status in ('unverified', 'invalid')
