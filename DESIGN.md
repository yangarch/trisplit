---
name: trisplit training report
description: Read recent training change, then inspect the evidence.
colors:
  background: "#fbfbfa"
  foreground: "#1d1d1b"
  muted: "#6b6b66"
  line: "#e3e3df"
  surface: "#ffffff"
  cycling: "#c2410c"
  swimming: "#0e7490"
  running: "#15803d"
  dark-background: "#16161a"
  dark-foreground: "#ececea"
  dark-muted: "#9a9a94"
  dark-line: "#2c2c31"
  dark-surface: "#1e1e23"
  dark-cycling: "#fb923c"
  dark-swimming: "#38bdf8"
  dark-running: "#4ade80"
typography:
  body:
    fontFamily: '-apple-system, BlinkMacSystemFont, Apple SD Gothic Neo, Noto Sans KR, sans-serif'
    fontSize: "16px"
    lineHeight: 1.6
  title:
    fontSize: "1.6rem"
    fontWeight: 700
    letterSpacing: "-0.025em"
  section:
    fontSize: "1.25rem"
    fontWeight: 700
  caption:
    fontSize: "0.875rem"
    lineHeight: 1.65
rounded:
  container: "12px"
  navigation: "6px"
spacing:
  compact: "8px"
  standard: "16px"
  section: "36px"
---
# Design System: trisplit reports

## Overview

A quiet training record: clear comparisons, restrained color and evidence that can be read on a phone. This documents the implemented static report, preserving the incumbent automatic light/dark palette and system typography.

## Colors

Orange marks cycling, cyan marks swimming and green marks running. Sport names accompany colors. Neutral lines separate information; accent color is reserved for navigation, links and data. The dark palette follows the reader's system preference.

## Typography

Use system Korean sans-serif with tabular numerals. Headings identify the subject directly. Body copy names the period and measurement basis. Explanations remain within 74ch. Values are readable text, never available only in a tooltip or a tiny chart label.

## Layout

The wrapper is at most 960px. Main content is at most 860px. Comparison rows use three columns above 640px and stack below it. Trend labels and totals stay above their bar on phones; desktop places labels, bars and totals in one row. Sport summaries and daily activity groups stack below 640px. Pages share navigation and a main landmark.

## Elevation & Depth

Flat surfaces and neutral separators establish groups. The selected navigation item uses a tonal background and an inset underline; content uses no decorative shadow.

## Shapes

Detailed tables and SVGs retain a bordered surface with 12px corners. Main comparisons, sport summaries and activity groups use separators rather than nested cards. Trend geometry has 3px corners.

## Components

Navigation targets are at least 44px high, wrap when necessary, and expose the current page. Links and disclosure controls have visible keyboard focus. Native details expose optional numeric evidence. Main trends are HTML geometry with text equivalents; detailed SVGs have accessible names and preserve a readable minimum width inside their scrolling container.

## Do's and Don'ts

- Do name periods, duration basis, missing coverage and partial-day status.
- Do keep essential main-page numbers visible without horizontal scrolling at 390px.
- Do retain the same sport-color mapping and label each sport in text.
- Don't shrink detailed chart text to fit a phone; keep a readable chart and scrolling container.
- Don't represent missing data as measured zero or turn telemetry into a readiness diagnosis.
