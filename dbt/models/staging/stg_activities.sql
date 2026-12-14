-- Deduplication remains in Silver. Measurement rules add a separate comparability gate.
with provenance as (
    select a.*,
        case
            when b._source_file like '%/intervals/normalized/%' then 'intervals'
            when b._source_file like '%/strava/raw-gpx/%' then 'strava'
            else 'unknown'
        end as collection_source
    from {{ source('silver', 'activities') }} a
    left join {{ source('bronze', 'activities') }} b on a.activity_id = b.activity_id
),
classified as (
    select a.*, r.rule_id as swim_measurement_rule_id,
        r.rule_version as swim_measurement_rule_version,
        case
            when a.sport <> 'swimming' then 'not_applicable'
            when a.moving_time is null or a.elapsed_time is null or a.distance_km is null
                or a.elapsed_time <= 0 or a.moving_time <= 0 or a.distance_km <= 0
                or a.moving_time > a.elapsed_time then 'invalid'
            when r.rule_id is null then 'unverified'
            when r.time_basis = 'rest_separated'
                and a.moving_time < r.ratio_threshold * a.elapsed_time then 'rest_separated'
            when r.time_basis = 'rest_included'
                and a.moving_time >= r.ratio_threshold * a.elapsed_time then 'rest_included'
            else 'unverified'
        end as swim_measurement_status
    from provenance a
    left join {{ ref('swim_measurement_rules') }} r
        on a.sport = 'swimming' and a.collection_source = r.collection_source
        and a.device_name = r.device_name
)
select
    activity_id,
    name,
    type,
    sport,
    gear_id,
    gear_label,
    device_name,
    start_ts_utc,
    start_date_key,
    year,
    month,
    distance_km,
    moving_h,
    elapsed_h,
    moving_time,
    elapsed_time,
    elev_m,
    avg_speed_kmh,
    max_speed_kmh,
    average_speed,
    average_heartrate,
    max_heartrate,
    average_cadence,
    average_watts,
    weighted_average_watts,
    max_watts,
    kilojoules,
    calories,
    suffer_score,
    is_indoor,
    has_gps,
    -- Legacy boolean stays conservative; explicit status distinguishes unknown from recorded rest.
    (sport = 'swimming' and swim_measurement_status <> 'rest_separated') as swim_rest_included,
    collection_source,
    swim_measurement_status,
    swim_measurement_rule_id,
    swim_measurement_rule_version,
    commute,
    description

from classified
where not is_duplicate
