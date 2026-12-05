#!/usr/bin/env python3
"""Cloud updater: use third-party PIT source, then guarded one-day Yahoo fallback.

Never publish a stale or failed result as a newly completed trading session.
No raw Yahoo quote files or large source Parquet objects are uploaded to GitHub.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import tempfile
from pathlib import Path
import shutil
import subprocess
import sys

from publish_summary import publish
import exchange_calendars as xcals
import pandas as pd

ROOT=Path(__file__).resolve().parent
OUT=ROOT/"public"
WORK=ROOT/"sp500_update_work"
CACHE=ROOT/"sp500_pit_cache"
PUBLISHED=[
    "latest.json",
    "latest.md",
    "sp500_pit_daily.csv",
    "sp500_pit_windows.csv",
    "sp500_pit_missing.csv",
    "sp500_pit_quality_report.txt",
    "sp500_pit_update_status.txt",
]

def last_expected_us_session(now=None):
    clock=pd.Timestamp(now or dt.datetime.now(dt.timezone.utc))
    if clock.tzinfo is None:
        raise ValueError("Timezone-aware clock required")
    clock=clock.tz_convert("UTC")
    cal=xcals.get_calendar("XNYS")
    sessions=cal.sessions_in_range((clock-pd.Timedelta(days=15)).date(),clock.date())
    closed=[s for s in sessions if cal.session_close(s)<=clock]
    if not closed:
        raise ValueError("No independently confirmed completed session")
    return closed[-1].date()

def session_lag(actual,target):
    if actual>target:
        raise ValueError("Future candidate date")
    cal=xcals.get_calendar("XNYS")
    sessions=[s.date() for s in cal.sessions_in_range(actual,target)]
    if not sessions or sessions[0]!=actual or sessions[-1]!=target:
        raise ValueError("Candidate or target is not an XNYS trading session")
    return len(sessions)-1

def validated_candidate(folder,target):
    # Existing publish() checks all five window statuses and high coverage.
    report=publish(folder)
    actual=dt.date.fromisoformat(report["asof_actual"])
    lag=session_lag(actual,target)
    with (folder/"sp500_pit_daily.csv").open(encoding="utf-8-sig",newline="") as stream:
        dates=[row["date"] for row in csv.DictReader(stream)]
    cal=xcals.get_calendar("XNYS")
    expected=[s.strftime("%Y-%m-%d") for s in cal.sessions_in_range(dates[0],dates[-1])]
    if len(dates)!=60 or dates!=expected:
        raise ValueError("Incomplete or nonconsecutive 60-session calendar")
    if [w["sessions"] for w in report["windows"]]!=[1,5,10,20,60]:
        raise ValueError("Incorrect five-window sequence")
    wanted="DATE_MATCHED" if lag==0 else "STALE_BEFORE_REQUESTED_DATE"
    if report["freshness"]!=wanted:
        raise ValueError("Candidate freshness flag disagrees with dates")
    if report["bridged_last_session"] and lag:
        raise ValueError("A lagged candidate cannot be a new one-day bridge")
    report.update(target_trade_date=target.isoformat(),lag_trading_sessions=lag)
    (folder/"latest.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\\n",encoding="utf-8")
    if not all((folder/name).is_file() for name in PUBLISHED):
        raise ValueError("Incomplete audited output set")
    return report

def publish_if_newer(folder,report):
    """Never regress the previously published actual session."""
    old=OUT/"latest.json"
    if old.exists():
        prior=json.loads(old.read_text(encoding="utf-8"))
        prior_date=prior["asof_actual"]
        if report["asof_actual"]<prior_date or (
            report["asof_actual"]==prior_date and report["lag_trading_sessions"]>0):
            print("PRESERVED_EXISTING_VALID_RESULT",prior_date,flush=True)
            return False
        # Prefer native history to a same-session provisional bridge.
        if report["asof_actual"]==prior_date and report["bridged_last_session"] and not prior.get("bridged_last_session",False):
            print("PRESERVED_EXISTING_NATIVE_RESULT",prior_date,flush=True)
            return False
    for name in PUBLISHED:
        shutil.copy2(folder/name,OUT/name)
    print("PUBLISHED_VALIDATED_SESSION",report["asof_actual"],"target",report["target_trade_date"],
          "lag",report["lag_trading_sessions"],flush=True)
    return True

def run(command):
    print("RUNNING:", " ".join(command), flush=True)
    return subprocess.run(command,cwd=ROOT,check=False).returncode

def main():
    asof=last_expected_us_session()
    WORK.mkdir(exist_ok=True,parents=True)
    OUT.mkdir(exist_ok=True,parents=True)
    print("Expected completed US session",asof,flush=True)
    # Separate native and bridge workspaces: a failed bridge cannot overwrite
    # an otherwise usable native historical candidate.
    with tempfile.TemporaryDirectory(prefix="attempt-",dir=WORK) as tmp:
        native_dir=Path(tmp)/"native"
        bridge_dir=Path(tmp)/"bridge"
        native_dir.mkdir()
        native=[sys.executable,str(ROOT/"sp500_pit_breadth_v4.py"),
                "--asof",str(asof),"--outdir",str(native_dir),"--cache",str(CACHE)]
        result=run(native)
        if result not in (0,2):
            print("SOURCE_FAILED: no validated historical base; preserving existing public result.",flush=True)
            return 1
        candidate=validated_candidate(native_dir,asof)
        selected=native_dir
        # Reuse the existing guarded one-session bridge ONLY with a validated
        # coherent raw historical base, never after a failed/incomplete download.
        if candidate["lag_trading_sessions"]==1:
            print("Trying existing safeguarded one-session fallback.",flush=True)
            shutil.copytree(native_dir,bridge_dir)
            fallback=[sys.executable,str(ROOT/"bridge_latest_session.py"),
                      "--asof",str(asof),"--outdir",str(bridge_dir),"--cache",str(CACHE)]
            if run(fallback)==0:
                try:
                    bridge=validated_candidate(bridge_dir,asof)
                    if bridge["lag_trading_sessions"]!=0 or not bridge["bridged_last_session"]:
                        raise ValueError("Bridge did not produce a current audited result")
                    selected,candidate=bridge_dir,bridge
                except (ValueError,KeyError,OSError) as exc:
                    print("BRIDGE_REJECTED:",str(exc),flush=True)
            else:
                print("BRIDGE_FAILED: retaining validated native candidate",flush=True)
        publish_if_newer(selected,candidate)
        # Exit 2 denotes a usable historical result, not a successful target-day refresh.
        return 0 if candidate["lag_trading_sessions"]==0 else 2

if __name__=="__main__":
    raise SystemExit(main())
