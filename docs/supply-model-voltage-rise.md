# A rejected ramp with sufficient current variation

A workload test on a Raspberry Pi 5 on 2026-12-08 reproduced a misleading
`measure_source_resistance` response in version 1.2.0. The action collected enough
samples and current variation, but reported that there was not enough spread in
the load and suggested increasing the workload.

## Completed measurement

The built-in action used three levels (0, 1 and 2 busy workers), with 12 seconds
of measurement per level after its normal settling delay.

| Busy workers | Samples | Mean estimated input current | Mean reported input voltage |
| --- | ---: | ---: | ---: |
| 0 | 37 | 0.640 A | 4.9537 V |
| 1 | 38 | 1.000 A | 4.9691 V |
| 2 | 38 | 1.290 A | 4.9806 V |

The action returned 113 points, a 1.003 A current span, an R-squared of 0.372,
and no resistance estimate. Both the 30-point minimum and the 0.15 A minimum
current span were satisfied. The fit was rejected because voltage did not
decrease with increasing estimated current, rather than because more load or
more samples were needed.

An independent monitor recorded 43 current/voltage pairs during the ramp. Their
current span was approximately 0.953 A, with a positive slope of approximately
0.037 V/A and an R-squared of 0.414. These are the actual pairs in
[`tests/fixtures/supply_model_rising_voltage.json`](../tests/fixtures/supply_model_rising_voltage.json),
used by the ramp-response regression. They are a separate measurement stream,
not reconstructed samples from the action's 113-point result. The fixture omits
timestamps, device identifiers and unrelated Home Assistant data.

The independent monitor saw a maximum temperature of 70.8 degrees Celsius and no
active firmware limit flags during this completed run. An earlier four-worker
attempt was stopped by an independent guard when the soft-temperature-limit
flag appeared at a reported 77.9 degrees Celsius. Advising more load would not
address the failed model assumption and could repeat that temperature event.

## Interpretation and response

The input current is estimated from PMIC-metered rail power using the
integration's conversion-efficiency assumption; it is not an external measurement
of the complete system input current. Voltage is also reported by the Pi's PMIC.
There were no external voltage/current measurements, so the cause of the positive
slope is not established and the data do not identify a faulty power supply.

The resistance and voltage-loss sensors correctly remained unknown. The fitting
math and acceptance criteria are unchanged by the error-message fix. The action
now reports the fitter's actual rejection reason, distinguishing insufficient
samples, insufficient current variation, zero numerical variance, and a voltage
relationship that cannot fit the passive-resistance model.
