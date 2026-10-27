#!/usr/bin/env node

export function airEnvironmentValue(canonicalName, legacyName, fallback = '') {
  return String(process.env[canonicalName] || process.env[legacyName] || fallback).trim();
}
