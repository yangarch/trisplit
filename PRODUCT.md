# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

The primary user is the athlete who owns these cycling, swimming and running records, checking the report on a phone or computer. The report is also public with the owner's approval.

## Product Purpose

Make recent training patterns and changes quick to understand. The owner confirmed a complete homepage reorganization and moving detailed analysis to a separate page on 2026-12-14.

## Operating Context

Python generates static HTML from the existing validated lakehouse. nginx serves the report. Collection, deduplication and coaching remain separate existing processes.

## Capabilities and Constraints

- Default comparison: the latest seven KST dates, including today, versus the preceding seven dates. Eight consecutive seven-day blocks show the longer context.
- Preserve power, FTP, fitting and long-ride analysis on a linked analysis page, and cumulative records on the records page.
- Keep missing measurements distinct from measured zero and swim rest-inclusive measurements distinct from active swim measurements.
- Do not infer training intent, symptoms, fitness changes or recovery readiness from telemetry alone. FTP remains user maintained.
- No additional collector, model call, notification, external font or chart dependency.
- Keep actual health data, generated HTML and real-data fixtures outside this public code repository.

## Product Principles

- Explain change before listing measurements.
- Compare equal periods and name each measurement's time basis.
- Make the primary result readable without horizontal scrolling on a phone.
- Preserve detailed evidence through clear navigation.
