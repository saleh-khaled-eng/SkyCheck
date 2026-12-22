# SkyCheck dashboard: references

Each design choice and the source it comes from.

| Choice in the dashboard | Source |
|---|---|
| Per-motor vibration features and comparing motors to find a damaged propeller | Ghalamchi, B., & Mueller, M. W. (2019). *Real-time vibration-based propeller fault diagnosis for multicopters.* UC Berkeley HiPeR Lab. https://hiperlab.berkeley.edu/wp-content/uploads/2019/10/2019-Real-time-vibration-based-propeller-fault-diagnosis-for-multicopters.pdf |
| Propeller damage detection and classification in multirotors (related work) | *Propeller damage detection, classification and estimation in multirotor vehicles*, arXiv:2410.05447 (2024). https://arxiv.org/html/2410.05447v1 |
| Vibration as a pre-flight health indicator on ArduPilot drones | ArduPilot Copter docs, *Measuring Vibration*. https://ardupilot.org/copter/docs/common-measuring-vibration.html |
| Four severity levels A/B/C/D (the idea only; our limits come from our own baseline, because ISO values are for industrial machines) | ISO 20816-3:2022, *Mechanical vibration: measurement and evaluation of machine vibration*, evaluation zones. Preview: https://webstore.ansi.org/preview-pages/ISO/preview_ISO+20816-3-2022.pdf |
| Baseline mean ± 3σ limits and the trend (control) chart | NIST/SEMATECH *e-Handbook of Statistical Methods*, section 6.3.2 (Shewhart control charts). https://itl.nist.gov/div898/handbook/pmc/section3/pmc32.htm |
| Weather as part of go / no-go (temperature, humidity, wind) | Gao, M., Hugenholtz, C. H., Fox, T. A., Kucharczyk, M., Barchyn, T. E., & Nesbit, P. R. (2021). *Weather constraints on global drone flyability.* Scientific Reports 11, 12092. https://www.nature.com/articles/s41598-021-91325-w |
| Pre-flight check of the aircraft and conditions before every flight | U.S. FAA, 14 CFR §107.49 *Preflight familiarization, inspection, and actions for aircraft operation*. https://www.law.cornell.edu/cfr/text/14/107.49 |
| Grey screen, colour only for abnormal states, the most important answer biggest | ANSI/ISA-101.01-2015 *Human Machine Interfaces for Process Automation Systems* (overview: https://blog.isa.org/the-high-performance-hmi) |
| One screen, glanceable, no decoration | Few, S. (2006). *Information Dashboard Design.* O'Reilly; Few, S. *Why Most Dashboards Fail*. https://blogs.ischool.berkeley.edu/i247s13/files/2013/02/WhyMostDashboardsFail.pdf |
| Edge / Fog / Cloud split (what runs where) | NIST SP 500-325, Iorga et al. (2018), *Fog Computing Conceptual Model*. https://doi.org/10.6028/NIST.SP.500-325 |
| Fog layer between devices and cloud (local decisions, works offline) | IEEE 1934-2018, *Standard for Adoption of OpenFog Reference Architecture for Fog Computing*. https://standards.ieee.org/ieee/1934/6019/ |
| Computing features on the device to cut bandwidth and latency | Shi, W., Cao, J., Zhang, Q., Li, Y., & Xu, L. (2016). *Edge Computing: Vision and Challenges.* IEEE Internet of Things Journal 3(5), 637-646. https://doi.org/10.1109/JIOT.2016.2579198 |
| Fog computing concept for IoT | Bonomi, F., Milito, R., Zhu, J., & Addepalli, S. (2012). *Fog computing and its role in the Internet of Things.* ACM MCC Workshop. https://doi.org/10.1145/2342509.2342513 |
| MQTT retained status, Last Will (node offline), QoS | OASIS *MQTT Version 5.0* standard. https://docs.oasis-open.org/mqtt/mqtt/v5.0/mqtt-v5.0.html |
| Broker passwords, ACL, TLS | Eclipse Mosquitto, *mosquitto.conf* manual. https://mosquitto.org/man/mosquitto-conf-5.html |
| Cloud copy of every check over HTTPS | ThingsBoard *HTTP Device API*. https://thingsboard.io/docs/reference/http-api/ |
| Quad-X motor numbering on the motor cards | ArduPilot *Connect ESCs and Motors* (motor order diagrams). https://ardupilot.org/copter/docs/connect-escs-and-motors.html |
| Charts | Chart.js 4.4.1, MIT licence (kept locally in `static/chart.umd.js`). https://www.chartjs.org |

Open-source code used (course rule: cite all code): Flask (BSD-3), Eclipse Paho MQTT Python client (EPL-2.0/EDL-1.0), Requests (Apache-2.0), Chart.js (MIT).
