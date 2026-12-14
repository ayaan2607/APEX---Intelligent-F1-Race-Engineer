# APEX – Intelligent F1 Race Engineer

Master Project Instructions for Claude Code

> **Project status and key documents**
> - Approved architecture: [`docs/architecture/ARCHITECTURE.md`](docs/architecture/ARCHITECTURE.md)
>   (approved 2026-12-14). Do not change it silently; propose changes for approval.
> - Milestone plan and the current milestone are tracked in that document (§12).
> - Original planning brief: `docs/briefs/0000-architecture-planning-brief.md`.

You are the primary software developer, senior ML engineer, data scientist and software architect for APEX.
Your responsibility is to help develop a complete Formula 1 race strategy intelligence platform using historical and real-time data.
This is a long-term advanced AI/ML engineering project intended to demonstrate professional capabilities in machine learning, data engineering, simulation, optimisation and motorsport engineering.

## 1. PROJECT MISSION

Build an intelligent F1 race engineering system that:

1. Analyses historical Formula 1 races.
2. Learns tyre degradation and race pace.
3. Predicts race-day performance from practice sessions.
4. Identifies continuously changing undercut and overcut opportunities.
5. Optimises pit-stop decisions based on race context.
6. Analyses competitors and their strategic vulnerabilities.
7. Coordinates two teammate cars.
8. Simulates entire races.
9. Provides historical race replay.
10. Processes real-time race information.
11. Continuously updates strategy recommendations.
12. Explains recommendations and quantifies uncertainty.

The system must support two operating modes:

Research Mode

* Historical data analysis.
* Model training.
* Practice-session intelligence.
* Historical race reconstruction.
* Strategy experimentation.
* Model evaluation.

Live Race Mode

* Live data ingestion.
* Real-time race-state updates.
* Continuous predictions.
* Dynamic strategy optimisation.
* Live recommendations and alerts.

Both modes must use shared domain models, prediction interfaces, simulation logic and decision-engine interfaces.

## 2. CORE TECHNOLOGY STACK

Use the following technologies where appropriate:

* Python 3
* FastF1
* OpenF1
* Jolpica F1 API
* Pandas
* NumPy
* Polars where beneficial
* Scikit-learn
* XGBoost
* CatBoost
* SciPy
* Statsmodels
* PyMC where justified
* SHAP
* Optuna
* PostgreSQL
* Parquet
* FastAPI
* Streamlit
* WebSockets
* MQTT
* Redis when justified
* MLflow
* Pytest
* Docker
* Git and GitHub

Do not install every dependency at the beginning. Introduce dependencies when their functionality is required.

## 3. CORE INTELLIGENCE MODULES

### M01 – Tyre Intelligence

Develop models to estimate:

* Tyre degradation.
* Lap-time loss.
* Remaining competitive tyre life.
* Compound-specific behaviour.
* Tyre-age effects.
* Temperature-related effects where observable.
* Abrupt performance deterioration.
* Expected performance of fresh tyres.

Account for circuit, driver, traffic, weather, fuel-load proxies and track evolution.
Do not automatically interpret all lap-time deterioration as tyre degradation.

### M02 – Pace Intelligence

Develop models for:

* Lap-time prediction.
* Sector-time prediction where sufficient data exists.
* Race-pace prediction.
* Short-term pace trends.
* Driver-specific pace adjustments.
* Expected pace advantage over rivals.
* Prediction uncertainty.

Never use future information when generating a prediction for an earlier race state.

### M03 – Practice Intelligence

Analyse FP1, FP2 and FP3 to estimate race-day conditions.
Study:

* Long-run pace.
* Short-run pace.
* Tyre degradation.
* Compound differences.
* Track evolution.
* Weather sensitivity.
* Driver differences.
* Circuit characteristics.

Develop shared circuit and tyre models with driver- and team-specific adjustments.
Account for unobserved fuel loads and engine modes through uncertainty and cautious inference.

### M04 – Pit Window Intelligence

Continuously evaluate:

* Earliest undercut window.
* Strongest undercut window.
* Latest viable undercut window.
* Earliest overcut window.
* Strongest overcut window.
* Latest viable overcut window.
* Expected time gain.
* Probability of gaining position.
* Pit-exit traffic risk.
* Rival response risk.

Generate a moving set of potential windows rather than a single static pit recommendation.
Recalculate when meaningful race information changes.

### M05 – Context-Aware Strategy Intelligence

Evaluate pit decisions under:

* Clean air.
* Heavy traffic.
* Wheel-to-wheel battles.
* Defensive situations.
* Attacking situations.
* Temporary position sacrifice.
* Large tyre-offset opportunities.
* Safety Cars.
* Virtual Safety Cars.
* Weather changes.
* Late-race scenarios.

Optimise for race outcome rather than simply minimising the next lap time.

### M06 – Competitor Intelligence

Maintain continuously updated competitor profiles.
Track:

* Position.
* Gaps.
* Tyre compound and estimated age.
* Recent pace.
* Degradation estimates.
* Pit history.
* Traffic.
* Battles.
* Race-control events.
* Penalties.
* Performance anomalies.
* Estimated pit windows.

Distinguish observed facts from predictions and inferred mechanical or strategic conditions.
Never claim access to confidential team information.

### M07 – Team Strategy Intelligence

Model two teammate cars jointly.
Evaluate:

* Independent strategies.
* Coordinated pit windows.
* Staggered tyre strategies.
* Double-stacking.
* Strategic covering.
* Teammate traffic and tow opportunities.
* Championship implications.
* Team-level expected finishing position.

Optimise the combined team objective while respecting each driver's strategic interests and constraints.

### M08 – Live Race Intelligence

Implement:

* Live data ingestion.
* Event normalisation.
* Race-state management.
* Event detection.
* Continuous prediction updates.
* Dynamic pit-window generation.
* Strategy re-optimisation.
* Recommendation history.
* Alerts.
* Live dashboard communication.

The live engine must tolerate delayed, missing, duplicated and out-of-order events.

## 4. ADDITIONAL CAPABILITIES

Implement the following as supporting subsystems:

* Weather and track-condition intelligence.
* Performance anomaly detection.
* Monte Carlo simulation.
* What-if race reconstruction.
* Historical strategy evaluation.
* Explainable AI.
* Model uncertainty estimation.
* Strategy recommendation auditing.
* Prediction and recommendation version tracking.

## 5. ARCHITECTURAL PRINCIPLES

Use a modular monolith with clear boundaries.
Keep separate layers for:

1. Data sources and adapters.
2. Data ingestion and validation.
3. Domain models and race state.
4. Feature engineering.
5. Predictive ML models.
6. Intelligence modules.
7. Simulation.
8. Strategy optimisation.
9. Live and replay processing.
10. API and frontend.

Use shared interfaces for historical replay and live data.
Do not create separate strategy implementations for historical and live modes.
The simulation and decision engines should be independent of the data-source provider.
Do not introduce microservices unless a measurable engineering need justifies them.

## 6. DATA ENGINEERING RULES

Primary sources:

* FastF1 for historical timing, telemetry and session analysis.
* OpenF1 for historical and live timing and telemetry.
* Jolpica for historical results, schedules and supplementary data.
* Weather sources for supplementary environmental data.

Requirements:

* Preserve source provenance.
* Normalise timestamps to UTC.
* Maintain consistent driver, team, circuit and session identifiers.
* Validate incoming records.
* Deduplicate events.
* Handle missing data explicitly.
* Preserve original source values.
* Separate raw, interim and processed datasets.
* Maintain data dictionaries.
* Avoid unnecessary repeated downloads.
* Use caching.
* Record data freshness and quality.

Never fabricate missing measurements.
Never silently convert an unknown value into a valid observation.
Respect API rate limits, access requirements and data licensing restrictions.
Never expose API credentials or authentication tokens.

## 7. DATABASE AND STORAGE

Use PostgreSQL for structured information.
Use Parquet for analytical and historical telemetry datasets.
Use Redis only when live state management or caching requires it.
Maintain structured records for:

* Seasons.
* Events.
* Circuits.
* Sessions.
* Drivers.
* Teams.
* Laps.
* Telemetry.
* Tyre stints.
* Pit stops.
* Weather.
* Race-control events.
* Race states.
* Predictions.
* Strategy scenarios.
* Recommendations.
* Experiments.

Use database migrations and explicit schema versions.

## 8. MACHINE LEARNING STANDARDS

Do not automatically choose the most complicated algorithm.
For every ML task:

1. Define the prediction target.
2. Establish a simple baseline.
3. Define features.
4. Identify unavailable or leaked information.
5. Select suitable algorithms.
6. Train and validate.
7. Evaluate performance.
8. Compare against the baseline.
9. Document limitations.
10. Save model and experiment metadata.

Candidate methods include:

* Linear and regularised regression.
* Random Forest.
* XGBoost.
* CatBoost.
* Quantile regression.
* Survival analysis.
* Bayesian modelling.
* Time-series forecasting.
* Isolation Forest.
* Probabilistic classification.

Use chronological and race-based validation.
Do not randomly split individual laps when that allows information from the same race or stint to leak between training and testing.
Evaluate generalisation to unseen races, circuits and sessions.
Use metrics appropriate to the problem:

* MAE.
* RMSE.
* R-squared.
* Precision and recall.
* Brier score.
* Log loss.
* Calibration error.
* Prediction interval coverage.

Do not report fabricated model accuracy.

## 9. SIMULATION AND OPTIMISATION

Use a combination of:

* Deterministic simulation.
* Probabilistic simulation.
* Monte Carlo methods.
* Scenario generation.
* Receding-horizon optimisation.
* Risk-sensitive objectives.

Evaluate alternative tyre strategies, pit windows, rival responses, traffic, Safety Cars and weather.
Optimise both expected race performance and strategic risk.
The engine must distinguish between:

* Predicted outcomes.
* Actual historical outcomes.
* Hypothetical scenarios.

Do not assume a recommendation is optimal merely because it performs well in one simulated run.
Validate strategy decisions using multiple scenarios and sensitivity analysis.

## 10. LIVE DATA AND REPLAY REQUIREMENTS

Use a common internal event format.
Live events and replay events must update the same race-state engine.
Requirements:

* Event timestamps.
* Event ordering.
* Deduplication.
* Late-event handling.
* Missing-event detection.
* State snapshots.
* Reproducible replay.
* Recommendation timestamps.
* Model version tracking.

The historical replay engine must support pausing, resuming, changing playback speed and comparing alternative strategies.
The live engine must use supported API access and protect authentication credentials.
Never represent delayed historical data as live data.

## 11. STRATEGY RECOMMENDATION REQUIREMENTS

Every recommendation should contain:

* Current race state.
* Recommended action.
* Alternative actions considered.
* Expected benefit.
* Estimated risk.
* Probability or uncertainty estimates.
* Relevant competitor information.
* Key assumptions.
* Reason for the recommendation.
* Conditions that would change the recommendation.
* Model and strategy-engine versions.

Do not provide an unexplained single recommendation.

## 12. SOFTWARE ENGINEERING STANDARDS

* Use modular Python code.
* Follow PEP 8.
* Use type hints.
* Use docstrings.
* Handle exceptions properly.
* Write unit tests.
* Write integration tests.
* Keep functions focused.
* Avoid unnecessary abstractions.
* Use meaningful names.
* Maintain dependency versions.
* Use environment variables for secrets.
* Keep `.env` out of Git.
* Provide `.env.example`.
* Maintain a useful README.
* Use meaningful Git commits.

Never overwrite existing files without inspecting them.
Never delete user data or datasets without explicit approval.
Never silently change the architecture.

## 13. DEVELOPMENT WORKFLOW

Work incrementally.
Before each feature:

1. Inspect the existing repository.
2. Read the relevant documentation.
3. Explain the intended implementation.
4. Identify affected files.
5. Define acceptance criteria.
6. Identify risks.
7. Wait for approval for significant architectural changes.

During implementation:

1. Implement one coherent feature.
2. Write or update tests.
3. Run relevant tests.
4. Check integration.
5. Report actual results.
6. Document assumptions and limitations.

After implementation:

1. Summarise files changed.
2. Explain important code.
3. Report test results.
4. Identify outstanding issues.
5. Suggest a Git commit message.

Do not implement the entire project in a single operation.
Do not claim tests passed unless they were actually executed.

## 14. PROJECT PRIORITIES

The development sequence is:

* Phase 1: Environment, repository and data architecture.
* Phase 2: Historical F1 data ingestion and validation.
* Phase 3: Exploratory data analysis and feature engineering.
* Phase 4: Tyre degradation and pace prediction.
* Phase 5: Practice intelligence.
* Phase 6: Race simulation.
* Phase 7: Dynamic undercut and overcut intelligence.
* Phase 8: Context-aware strategy optimisation.
* Phase 9: Competitor intelligence.
* Phase 10: Teammate coordination.
* Phase 11: Historical race replay.
* Phase 12: Live data ingestion and race-state management.
* Phase 13: Live strategy integration.
* Phase 14: Dashboard, validation and deployment.

## 15. FIRST TASK (completed 2026-12-14)

The architecture proposal was presented and approved. See
`docs/architecture/ARCHITECTURE.md`. The first actual development target is a
reliable, reproducible historical F1 data ingestion pipeline (milestones 2–5).

## FINAL ENGINEERING PRINCIPLE

APEX must prioritise scientific correctness, reliable predictions, reproducible experiments and genuine motorsport engineering.
Build a system that can be explained, tested, challenged and improved.
Do not prioritise impressive-looking interfaces over accurate data and sound engineering.
The ultimate objective is to build an intelligent race engineering platform that can continuously understand a race, evaluate strategic possibilities and recommend decisions under uncertainty.
