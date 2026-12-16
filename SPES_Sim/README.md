# SPES Simulator

## Project files

| File | Description |
|---|---|
| `spes_simulator.py` | Main SPES implementation. Performs function categorisation, forgetting, correlation analysis, strategy validation and evaluation simulation. |
| `spes_rules.py` | Contains the categorisation rules and strategy definitions used by the profile generator. |
| `azure_profiles.py` | Generates function profiles and invocation replay data for controller integration and Locust testing. |


## 1. Running the SPES simulation

Run the main simulator using the processed Azure Functions dataset:

```powershell
python spes_simulator.py --data-dir "..\Azure_Traces\processed-spes" --output-dir "..\Results\SPES_Final"
```

The simulation produces:

- `category_assignments.csv` – category assigned to each function.
- `category_counts.csv` – number of functions in each category.
- `correlation_candidates.csv` – identified function correlations.
- `strategy_validation.csv` – supplementary strategy validation results.
- `per_function_results.csv` – evaluation metrics for individual functions.
- `memory_usage_by_minute.csv` – memory usage throughout the evaluation.
- `summary.json` – overall simulation results and configuration.

## 2. Controller profiles and Locust data

Run this when preparing controller integration or Locust testing:

```powershell
python azure_profiles.py --data-dir "..\Azure_Traces\processed-spes" --results-dir "..\Results\SPES_Final" --out-dir "..\Results\Profiles"
```

Generated files:

- `category_summary.csv` – category counts and evaluation metrics.
- `function_profiles.json` – selected function profiles, including categories, waiting-time information and provisioning parameters.
- `replay/` – invocation replay files for Locust.

Useful options:

- `--slot-seconds 6` – plays back one Azure minute in six seconds.
- `--max-functions 10` – limits the number of generated demo profiles.
- `--call-cap 20` – limits calls within the replay data.

Times in the profiles are expressed in slots. One slot represents one Azure minute.


## Limitations

- The implementation is an independent SPES implementation, not the authors' original source code.
- The Regular-window patch has only been checked using synthetic data.
- Azure function identifiers require mapping to the corresponding deployed functions before controller integration.
- Simulation results do not represent live Kubernetes performance.