# How this is made

Which Regulations.gov dockets drew public comments each week, counted from the [spicy-regs](https://github.com/civictechdc/spicy-regs) mirror of regulations.gov.

- Data: [spicy-regs mirror](https://github.com/civictechdc/spicy-regs), which can run slightly below regulations.gov's own API for busy dockets ([checks](https://github.com/abigailhaddad/reg-comments-weekly/tree/main/proof)); a day the mirror is missing is counted from regulations.gov's own API ([fill.py](https://github.com/abigailhaddad/reg-comments-weekly/blob/main/src/fill.py))
- Selection: [selection rules](https://github.com/abigailhaddad/reg-comments-weekly/blob/main/config/reg-comments-weekly.yaml), applied in [report.py](https://github.com/abigailhaddad/reg-comments-weekly/blob/main/src/report.py); dockets under the weekly minimum are left out of the sections but kept in [each week's CSV](https://github.com/abigailhaddad/reg-comments-weekly/tree/main/digests/data)
- Claude: [prompts and settings](https://github.com/abigailhaddad/reg-comments-weekly/blob/main/config/reg-comments-weekly.yaml) (opening paragraph and sampled summaries)
- Comment links: the numbered links after a summary sentence go to the sampled comments Claude says it draws on; a second model read each linked comment and links it did not confirm were dropped ([kept and dropped links](https://github.com/abigailhaddad/reg-comments-weekly/tree/main/digests/samples))
- Checks: [opening.py](https://github.com/abigailhaddad/reg-comments-weekly/blob/main/src/opening.py), [sampled comment IDs](https://github.com/abigailhaddad/reg-comments-weekly/tree/main/digests/samples)
