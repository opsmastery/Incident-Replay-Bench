# ITBench Importer Guide

This document explains how to use the ITBench importer functionality in Incident Replay Bench.

## Overview

The `bench pack import itbench` command allows you to convert ITBench-Lite SRE scenarios into incident packs that can be used with Incident Replay Bench. This enables you to leverage real-world SRE scenarios from the ITBench benchmark while maintaining compatibility with Incident Replay Bench's evaluation framework.

## Prerequisites

1. Install the required dependencies:
   ```bash
   pip install huggingface_hub
   ```

2. Download ITBench-Lite dataset from Hugging Face:
   ```bash
   # Download specific scenarios (e.g., Scenario-1 and Scenario-2)
   uv run hf download \
     ibm-research/ITBench-Lite \
     --repo-type dataset \
     --include "snapshots/sre/v0.2-*/Scenario-1/*" \
     --include "snapshots/sre/v0.2-*/Scenario-2/*" \
     --local-dir ./ITBench-Lite

   # Or download all SRE scenarios
   uv run hf download \
     ibm-research/ITBench-Lite \
     --repo-type dataset \
     --include "snapshots/sre/v0.2-*/Scenario-*" \
     --local-dir ./ITBench-Lite
   ```

## Usage

### Basic Import Command

```bash
# Import one scenario into a new pack folder
bench pack import itbench ./ITBench-Lite/snapshots/sre/v0.2-B96DF826-4BB2-4B62-97AB-6D84254C53D7/Scenario-1 --out my-imported-pack

# Import with fault-injector events hidden (recommended for cleaner data)
bench pack import itbench ./ITBench-Lite/snapshots/sre/v0.2-B96DF826-4BB2-4B62-97AB-6D84254C53D7/Scenario-1 --out my-imported-pack --hide-fault-objects
```

### Command Options

- `--out`: Required. The output pack folder name (kebab-case)
- `--snapshot`: Optional. ITBench snapshot folder name for source URL (default: v0.2-B96DF826-...)
- `--hide-fault-objects`: Optional. Hide the fault injector (Chaos Mesh): its events, its objects, CRDs and namespace, and its traces in other objects (Node image lists, ConfigMap lines)

## What Gets Imported

The importer converts ITBench files into Incident Replay Bench pack structure:

| ITBench File | Converted To |
|--------------|--------------|
| `alerts/alerts_at_*.json` | `alert.json` |
| `metrics/pod_*_raw.tsv`, `metrics/service_*_raw.tsv` | `telemetry/metrics.parquet` |
| `otel_logs_raw.tsv` | `telemetry/logs.parquet` |
| `otel_traces_raw.tsv` | `telemetry/traces.parquet` |
| `k8s_events_raw.tsv` | `telemetry/events.json` and `changes.json` |
| `k8s_objects_raw.tsv` | `k8s/objects.jsonl` (no Secrets; see PACK-SPEC, `k8s/`); ConfigMap data changes also go to `changes.json` |
| `ground_truth.yaml` | `truth.yaml` |

## Validation

After importing, validate the pack:

```bash
# Validate the imported pack
bench pack validate my-imported-pack

# Check for potential leaks (recommended step)
bench pack validate my-imported-pack --check-leaks
```

## Output Example

When you run the import command, you'll see output like:
```
OK    t0 2025-07-14T15:42:00Z
OK    metrics: 12345
OK    logs: 6789
OK    traces: 2345
OK    events: 123
OK    changes: 45
OK    fault-injector events hidden: 12
NOTE  no deployment or ConfigMap changes in the window: changes.json is empty
OK    wrote my-imported-pack (valid; review: pending). Run bench pack validate for leaks.
```

## Important Notes

1. **Review Status**: All imported packs are automatically marked with `review: pending` to indicate they need human review before being used in competitions or evaluations.

2. **License Compliance**: Imported packs retain the Apache 2.0 license from ITBench-Lite and include proper attribution in their README.md files.

3. **Fault Injector Objects**: By default, Kubernetes events about fault injection tools (like Chaos Mesh) are included. Use `--hide-fault-objects` to remove these for cleaner data analysis.

4. **Pack Location**: Imported packs live on the lab machine in `packs.local/`, never in this repository.

## Troubleshooting

### Common Issues

1. **Import fails with "cannot map root cause to a service"**:
   - This occurs when the root cause is not a service (e.g., a Namespace or ResourceQuota)
   - The importer will note this in `truth.yaml` with a `# review:` comment
   - A human reviewer should verify these mappings

2. **Empty changes.json**: 
   - Some scenarios have no application deployments or ConfigMap changes in the window
   - This is normal for ITBench scenarios that use fault injection tools rather than deployments or config

3. **Leak scanner warnings**:
   - These are expected false positives from system evidence (quota rejections, crash-loop events)
   - They represent what an SRE would see and are acceptable

## Related Documentation

- [IMPORTERS-SPIKE.md](../docs/IMPORTERS-SPIKE.md) - Original spike documentation
- [PACK-SPEC.md](../docs/PACK-SPEC.md) - Incident pack specification