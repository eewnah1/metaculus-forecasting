# Calibration summary

Generated: 2027-01-01 10:15 UTC

Resolved binary forecasts: 9
Mean Brier score: 0.2427 (lower is better; 0.2500 is uninformative coin-flip calibration)
Mean forecast probability: 46.72%
Observed positive rate: 66.67%

Calibration bins:
| Forecast bin | Count | Mean forecast | Observed positive rate | Mean Brier |
|---|---:|---:|---:|---:|
| 0%–20% | 3 | 2.5% | 33.3% | 0.307 |
| 20%–40% | 1 | 22.0% | 100.0% | 0.608 |
| 40%–60% | 1 | 58.0% | 100.0% | 0.176 |
| 60%–80% | 2 | 71.5% | 50.0% | 0.235 |
| 80%–100% | 2 | 95.0% | 100.0% | 0.003 |

Operational adjustment:
- If observed positive rates are below forecast probabilities in high bins, be less extreme upward.
- If observed positive rates are above forecast probabilities in low bins, be less extreme downward.
- Preserve uncertainty when resolution criteria are ambiguous or evidence is thin.

Recent resolved binary forecasts:
- Will the Bank of Japan’s December 2026 Summary of Opinions use the word “neutral” at least five times?: forecast 65.0%, outcome NO, Brier 0.423
- Will the Case-Shiller home price index for Tampa rise year over year in October 2026?: forecast 22.0%, outcome YES, Brier 0.608
- Will China's Manufacturing PMI rise during December 2026?: forecast 58.0%, outcome YES, Brier 0.176
- Will Tesla deliver a production Cybercab to an external retail customer before January 1, 2027?: forecast 78.0%, outcome YES, Brier 0.048
- Will Gadi Eisenkot be serving as Prime Minister of Israel on December 31, 2026?: forecast 98.0%, outcome YES, Brier 0.000
- Will Ukraine have de facto control of Dobropillia, Donetsk on December 31, 2026?: forecast 92.0%, outcome YES, Brier 0.006
- Will the United States attack Cuba before 2027?: forecast 4.0%, outcome YES, Brier 0.922
- Will there be a bilateral ceasefire in the Russo-Ukrainian conflict before 2027?: forecast 2.0%, outcome NO, Brier 0.000
- Will an AI-created song chart in the top 20 of the Billboard Hot 100 before 2027?: forecast 1.5%, outcome NO, Brier 0.000
