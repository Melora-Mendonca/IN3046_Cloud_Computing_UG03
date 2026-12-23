# SPES Simulator

## Project files

| File | Description |
|---|---|
| `spes_simulator.py` | Main SPES implementation. Performs function categorisation, forgetting, correlation analysis, strategy validation and evaluation simulation. |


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


## Limitations

- The implementation is an independent SPES implementation, not the authors' original source code.
- The Regular-window patch has only been checked using synthetic data.
- Azure function identifiers require mapping to the corresponding deployed functions before controller integration.
- Simulation results do not represent live Kubernetes performance.
