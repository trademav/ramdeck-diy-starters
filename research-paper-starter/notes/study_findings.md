# Study Notes & Research Objective (Simulated Open-Access Benchmark Dataset)

> **Data Notice:** `data/sleep_hrv_cohort.csv` (`N = 180` synthetic participant records) is a completely non-PHI simulated dataset created for reproducible local-AI research demos.

## 1. Research Question & Hypothesis
- **Title Direction:** Circadian Sleep Regularity vs. Nocturnal Heart Rate Variability (RMSSD) and Autonomic Recovery Across Daytime Regular, Irregular, and Rotating Late-Shift Schedules.
- **Primary Hypothesis:** Higher day-to-day sleep regularity (`sleep_regularity_index`, SRI `0–100`) predicts significantly higher nocturnal vagal heart rate variability (`rmssd_ms`), lower resting heart rate (`resting_hr_bpm`), greater slow-wave deep sleep (`deep_sleep_pct`), and lower perceived stress (`perceived_stress_score`) independently of total nightly sleep duration (`sleep_hours`).

## 2. Study Variables (`data/sleep_hrv_cohort.csv`)
- `participant_id`: Anonymized ID (`SHV-001` through `SHV-180`)
- `group`: `Regular_Sleep` (`n=60`), `Irregular_Sleep` (`n=60`), `Late_Shift` (`n=60`)
- `sleep_hours`: Mean nightly total sleep time (hours)
- `sleep_regularity_index`: Multi-day circadian sleep-wake regularity index (`0–100` scale)
- `rmssd_ms`: Nocturnal root mean square of successive RR interval differences (milliseconds, autonomic HRV marker)
- `resting_hr_bpm`: Nocturnal resting heart rate (beats per minute)
- `deep_sleep_pct`: Percentage of sleep period in slow-wave sleep (`%`)
- `perceived_stress_score`: PSS subjective stress score (`0–40`)
- `age`, `sex`: Demographics (`22–62` years, balanced male/female)

## 3. Publication Specifications (Peer-Reviewed Clinical Journal Standard)

All generated figures and the final manuscript must meet peer-reviewed cardiovascular and internal medicine journal typography, statistical reporting, and visual hierarchy standards:

- **General Statistical & Label Rules:**
  - Format group names in all figures, tables, and prose strictly as `Regular Sleep`, `Irregular Sleep`, and `Late Shift` (**never** raw CSV underscores like `Irregular_Sleep`).
  - Format P values cleanly (`P < 0.001` when `< 0.001`, or `P = 0.XX` — **never** print `p = 0.000` or `P = 0.000`).
  - Color palette: Clinical Navy (`#1B365D`), Clinical Teal (`#1F7A8C`), Warm Slate (`#4A5568`), Muted Burgundy (`#A63A50`), crisp off-white/white card panels (`#F8FAFC` / `#FFFFFF`). Remove top and right plot spines.

- **Figure 1 (`figures/fig1_central_illustration.html` -> `figures/fig1_central_illustration.png`) — Structured Visual Abstract (Central Illustration):**
  - Build as a self-contained `1200x720` (`width: 1200px; height: 720px; overflow: hidden;`) HTML/CSS Grid + inline SVG visual abstract card in `figures/fig1_central_illustration.html` populated directly from computed metrics in `output/stats_summary.json` (zero cartoon artwork; `verify_central_illustration.py` renders it to `2400x1440` PNG).
  - Include 4 crisp, balanced panels with generous margins and zero overlapping text:
    1. **Header Band:** Deep Clinical Navy (`#1B365D`) banner labeled `CENTRAL ILLUSTRATION` · `Circadian Sleep Regularity and Nocturnal Heart Rate Variability` · `Simulated Prospective Wearable Cohort (N = 180)`.
    2. **Left Panel (`COHORT & SLEEP REGULARITY EXPOSURE`):** Three clean cohort arms (`n = 60` each) with visual horizontal bars: `Regular Sleep` (`SRI 82.5 ± 4.8`), `Irregular Sleep` (`SRI 58.9 ± 6.9`), and `Late Shift` (`SRI 43.5 ± 9.2`) dynamically populated from `stats_summary.json`.
    3. **Right Panel (`PRIMARY AUTONOMIC OUTCOMES`):** Clean horizontal CSS/SVG bar chart showing `Nocturnal RMSSD (ms)` across the 3 arms (`53.2 vs 37.8 vs 29.8 ms`, `ANOVA F = 155.10, P < 0.001`) plus 3 summary KPI tiles (`Resting HR (bpm)`, `Slow-Wave Deep Sleep (%)`, and `SRI–RMSSD Correlation r = 0.77, P < 0.001`).
    4. **Bottom Banner (`CLINICAL TAKEAWAY`):** Concise 1-sentence conclusion grounded in the computed cohort metrics.

- **Figure 2 (`figures/fig2_group_hrv.png`) — 3-Panel Autonomic Outcome Comparison:**
  - 3 side-by-side panels: `A. Nocturnal RMSSD (ms)`, `B. Resting Heart Rate (bpm)`, `C. Slow-Wave Deep Sleep (%)` ordered strictly `Regular Sleep`, `Irregular Sleep`, `Late Shift`.
  - Overlay semi-transparent individual participant jitter points (`alpha=0.45`) with clean boxplots (or IQR bars) and diamond group means, plus pairwise Bonferroni-adjusted Welch's t-test significance brackets (`P < 0.001`) cleanly positioned above the highest points.

- **Figure 3 (`figures/fig3_regularity_correlation.png`) — SRI vs. Nocturnal RMSSD Regression:**
  - Scatter plot of `Sleep Regularity Index (0–100)` vs. `Nocturnal RMSSD (ms)` colored by clean group labels (`Regular Sleep`, `Irregular Sleep`, `Late Shift`) with an **overall OLS linear regression line and shaded 95% confidence interval band**.
  - Clean upper-left annotation box reporting `Overall Pearson r = 0.77` (or exact `.2f`/`.3f`), `P < 0.001`, `N = 180`.

- **Output Stats JSON (`output/stats_summary.json`):**
  - Store `total_n: 180`, per-group Mean, SD, n, female count/%, one-way ANOVA `F` & `p` for all 7 variables (`age`, `sleep_hours`, `sleep_regularity_index`, `rmssd_ms`, `resting_hr_bpm`, `deep_sleep_pct`, `perceived_stress_score`), pairwise Bonferroni-adjusted Welch's t-test `p` values (`scipy.stats.ttest_ind(..., equal_var=False)`), and overall Pearson `r` & `p` between SRI and RMSSD.

- **Target Manuscript (`output/manuscript.html`):**
  - Clean centered peer-reviewed clinical journal sheet (`max-width: 920px`, crisp serif body + clean sans-serif labels/headings, `margin: 36px auto`):
    - **Editorial Masthead:** `ORIGINAL INVESTIGATION` · `CIRCADIAN CARDIOLOGY & AUTONOMIC MEDICINE`
    - **Title & Byline:** Clean title + `TradeMAV Research Group · Local Cluster Benchmark`
    - **Structured Abstract** (`Importance`/`Background`, `Design, Setting, and Participants`/`Methods`, `Results`, `Conclusions and Relevance`) + a light-navy-tinted **Key Points** box (`Question`, `Findings`, `Meaning`).
    - **Figure 1 (`../figures/fig1_central_illustration.png`)** prominently embedded with a formal journal caption (`Figure 1. Central Illustration...`).
    - **Booktabs-style Table 1 (`Table 1. Baseline Characteristics and Nocturnal Autonomic Outcomes by Sleep Schedule`):** Top, header-mid, and bottom rules ONLY (**zero** vertical borders, **zero** repeated ANOVA F/Pearson columns!). Columns: `Characteristic | Regular Sleep (n = 60) | Irregular Sleep (n = 60) | Late Shift (n = 60) | P Value`. Rows for all 8 clinical characteristics (`Age, mean (SD), y`, `Female sex, No. (%)`, `Sleep duration, mean (SD), h`, `Sleep Regularity Index, mean (SD)`, `Nocturnal RMSSD, mean (SD), ms`, `Resting heart rate, mean (SD), bpm`, `Slow-wave deep sleep, mean (SD), %`, `Perceived Stress Score, mean (SD)`), plus a clean statistical footnote.
    - Full multi-paragraph **Introduction** (grounding the gap using `notes/literature_brief.md`), **Methods** (cohort design, wearable endpoints, one-way ANOVA, pairwise Bonferroni-adjusted Welch's t-tests, OLS/Pearson, simulated benchmark disclosure), **Results** (embedding `../figures/fig2_group_hrv.png` and `../figures/fig3_regularity_correlation.png` with formal figure legends), **Discussion**, **Limitations**, and numbered **References**.
