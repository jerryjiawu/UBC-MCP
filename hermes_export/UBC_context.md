# Jerry: UBC context for Hermes (snapshot Mon Nov 16 2026, Vancouver time)

Use this as reference material. Short facts live in USER.md and MEMORY.md.

## Who / program
- First-year B.A.Sc. (UBC Vancouver). Term 1 runs Sep 8 to Dec 7 2026; finals Dec 8 to 22.
- Term 2 (Jan 5 to Apr 12 2027): APSC 101, MATH 101, MATH 152, PHYS 158, PHYS 159, PHYS 170, ECON 102.
- Interests: control systems and feedback loops; considering Manufacturing Eng (MANU) for 2nd-year placement; also asked about CHBE.
- UBC Rover Electrical subteam (Electrical Lead Darwyn Montreuil). Hand-assembling a power distribution board (PDB_5V).
- Home/family in Calgary.

## Term 1 courses
| Course | Section | Canvas / LMS | Notes |
|---|---|---|---|
| APSC 100 | 101, studio L1N, team N2 | Canvas 193839 | Mon studio 10:00-12:00 EDC 301; lecture Mon/Fri 8:00 |
| APSC 160 | 102, lab L1H | Canvas 205734 | Wed lab 16:00-18:00; ORCA exams (PrairieTest) |
| CHEM 154 | 166, online lab L01 | Canvas 205286 (all lectures), 190470 (sec 166), 205319 (lab) | Achieve (Macmillan) for homework |
| MATH 100 | 1A3 / A37 | Brightspace ou=7067 (ubc.brightspace.com) | WeBWorK, ComPAIR |
| PHYS 157 | 101, tutorial T1E | Canvas 194749 | Mastering Physics |
| WRDS 150 | 462 | Canvas 203777 | Thu 19:00-22:00 |

## Upcoming (as of Nov 16)
- APSC 100 Module 2 oral presentation: Mon Nov 16 studio. 9 min total, every member speaks at least 60 s, then up to 3 min Q&A. Upload a PDF named with the team number (e.g. "N2 - Week 11 Studio Submission") before studio; the LAST slide must be the GenAI citation slide (required even if no GenAI used). Team N2 recommends West 14th Ave (Balaclava to Alder). Known deck fixes: add GenAI slide; GHG figure should be about 3.16 t/month (slide says 4.16); cost-per-cyclist formula must show the 0.43 factor; reconcile the utility-pole and parking arguments; state the sensitivity weights.
- APSC 100 Target Design Specifications 2 (updated), team submission due Mon Nov 16 7:00 AM; Final version due Mon Nov 23. Version 1 file: Design Specification_N2.xlsx.
- APSC 100 Module 2 iPeer opens Nov 23, due Nov 30 8 AM.
- APSC 160 Midterm 2: ORCA window Nov 16 to 21 (110 min). Jerry is booked Thu Nov 19 4:00 PM, ICCS 008. PrairieLearn practice sets 1 to 5 were generated for it.
- PHYS 157 Quiz 3: ORCA window Nov 16 to 21.
- CHEM 154 Midterm 2: Fri Nov 20 6:30 to 7:30 PM, in person, Units 6 to 8 (thermodynamics), equation sheet provided incl. bond enthalpies.
- WRDS 150: Peer Review Draft (10 pts = 5% of grade) due Wed Nov 18 11:59 PM, unsubmitted; Literature Review (30%) due Nov 25.

## Grading
- APSC 100: online 10%, midterm 10%, final 25%, team quizzes 5%, studios 5%, projects 40%, ProD 5%. Module 2 project = 13% of the course. Must average at least 50% on midterm + final.
- CHEM 154: section activities 5%, Achieve 10% (best 8 of the assignments), midterm 1 12.5%, midterm 2 12.5%, final 45%, lab 15%.
- PHYS 157: reading quizzes 3%, tutorials 6%, Mastering Physics 4%, written HW 2%, quizzes 20%, midterm 25%, final 40%.
- WRDS 150: engagement 12%, gist notes 8%, certificates 2%, article summary 8%, topic proposal 15%, peer review 5%, literature review 30%, presentation 15%, instructor engagement 5% (slides category 15% as listed in Canvas).
- APSC 160: worksheets 15%, labs (best 8 of 9) 25%, midterms 30% (two), final 30%.

## CHEM 154 study notes (Midterm 2)
- Chemistry sign convention: $\Delta U = q + w$ (w negative when the system does work). Physics: $\Delta U = Q - W$.
- Chem-only equations: $PV = nRT$; $q = mc\Delta T$; $q = n\Delta H_{phase}$; $w = -P_{ext}\Delta V$; $w = -\Delta n_{gas}RT$; $\Delta H = \Delta U + \Delta n_{gas}RT$; Hess's law and bond enthalpies ($\Delta H = \sum$ broken $-\sum$ formed); $\Delta S = q_{rev}/T$ (phase change: $n\Delta H/T$); $\Delta S_{surr} = -\Delta H/T$; $S = k\ln W$; $\Delta G = \Delta H - T\Delta S$ (convert J to kJ); $T = \Delta H/\Delta S$.
- Physics-only (not needed in CHEM): $\Delta U = nC_V\Delta T$, $PV^\gamma$, adiabatic work, Carnot, T-S diagram areas.
- Past exams: chem_2025_MT2.pdf with key, plus 2024/2023/2022 MT2-only PDFs, in UBC MCP\mcp-files. Plan: timed 60 min attempt on 2025 MT2 first.
- Solutions PDFs for Unit 6, 7, 8 worksheets exist in the CHEM 154 folder.

## Tooling (all under C:\Users\itsro\OneDrive\Documents\UBC MCP unless noted)
- ubc-mcp: authenticated Canvas/Brightspace browser (Selenium). fetch_api is GET-only; click_element is blocked on Canvas for non-link elements. download_file saves into mcp-files\.
- google-tasks-mcp (known issue: refresh token expires, fix by running `python google_tasks_mcp.py --auth`), gmail-mcp, habitica-mcp, garmin-mcp, prairie-practice-mcp (practice app at http://127.0.0.1:5070), ssh-mcp, mcp_manager.py dashboard (http://127.0.0.1:5055).
- Course files: C:\Users\itsro\OneDrive\Documents\UBC\<APSC 100 | APSC 160 | CHEM 154 | MATH 100 | PHYS 157 | WRDS 150>.
- Deadlines belong in Google Tasks, not as Google Calendar blocks.

## Home NUC
- Intel NUC home server (Nextcloud, 8 TB HDD at /mnt/data), managed over SSH. It sits on UBC's spotty "ubciot" Wi-Fi and its IP changes by DHCP, so it looks "down" while still on. SSH tool is configured for 10.200.118.212; current IP 10.200.222.14. Proposed fix: update the configured IP, then use Tailscale. Not yet done.
- Desk gear: Corsair K60, Govee LED strip (relaxing orange ff2f01, cool white for studying), IR-remote LED strip on Arduino.

## Pending / open items
- NUC: decide whether to update the SSH tool IP and set up Tailscale.
- Habitica tweaks after restarting Claude Desktop: rewards 20/15/40 gold, positive habits up-only and negative habits down-only, daily "Review today's lecture slides" Mon to Fri.
- CHEM Achieve: log in through Canvas (Modules > Achieve / Macmillan Learning > Achieve Home) and use the ungraded practice versions of closed assignments for Units 6 to 8.
- Offered but not done: CHEM-only version of the thermodynamics workbook, marking the timed 2025 MT2 attempt, weekly study plan, needed-final-scores calculation.
