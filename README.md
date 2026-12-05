# us-market-breadth
US Market Breadth Database V2.0


## PIT update safeguards
Existing schedule and sources remain unchanged. Downloads retry a bounded three times for transient 404/network/incomplete responses, never retry rate-limit or authorization denials. All three release assets must have stable metadata, expected sizes and valid file signatures; raw data stay in the job's local scratch/cache, not in the repository or shared artifacts. XNYS closed sessions and all 311 SPY warm-up sessions are independently checked. The existing high-coverage PIT formulas and guarded one-session Yahoo bridge are unchanged. A failed bridge cannot destroy a valid native candidate. A newer, validated lagged result may replace an older result with its actual date, target and lag explicit; an older or unavailable result never replaces a newer valid snapshot. A lagged result still fails the target-day check in Actions. No new schedule or provider is introduced. Public output remains the existing derived-statistics set, not official index breadth.
