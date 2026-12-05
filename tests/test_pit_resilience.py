"""Offline synthetic tests; no third-party downloads or Yahoo requests."""
import csv
import datetime as dt
import io
import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
import exchange_calendars as xcals
import sp500_pit_breadth_v4 as native
import run_cloud_update as cloud

class DownloadTests(unittest.TestCase):
    def test_metadata_uses_official_token_without_redirect_forwarding(self):
        fake="synthetic-test-token"
        with patch.dict(os.environ,{"PIT_RELEASE_METADATA_TOKEN":fake}), patch.object(native,"urlopen",return_value=io.BytesIO(b'{"assets":[]}')) as get:
            self.assertEqual(native.remote_assets(),{})
            req=get.call_args.args[0]
            self.assertEqual(req.full_url,native.META_API)
            self.assertEqual(req.get_header("Authorization"),"Bearer "+fake)
            self.assertNotIn("Authorization",req.headers)

    def test_metadata_denial_not_retried_or_downgraded(self):
        with patch.dict(os.environ,{"PIT_RELEASE_METADATA_TOKEN":"synthetic-test-token"}), patch.object(native,"urlopen",side_effect=HTTPError(native.META_API,403,"rate limit",{},None)) as get:
            self.assertIsNone(native.remote_assets())
            self.assertEqual(get.call_count,1)

    def test_404_then_success(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(native,"urlopen",side_effect=[HTTPError("https://example.invalid",404,"missing",{},None),io.BytesIO(b"PAR1abcdefghPAR1")]) as get, patch.object(native.time,"sleep") as sleep:
                p=native.download_if_needed(Path(d),"prices.parquet",1,expected_size=16)
                self.assertEqual(p.read_bytes(),b"PAR1abcdefghPAR1")
                self.assertEqual(get.call_count,2)
                sleep.assert_called_once_with(5)

    def test_404_exhaustion_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"prices.parquet"
            p.write_bytes(b"PAR1originalPAR1")
            with patch.object(native,"urlopen",side_effect=HTTPError("https://example.invalid",404,"missing",{},None)) as get, patch.object(native.time,"sleep"):
                with self.assertRaises(HTTPError):
                    native.download_if_needed(Path(d),p.name,1,force=True)
            self.assertEqual(get.call_count,3)
            self.assertEqual(p.read_bytes(),b"PAR1originalPAR1")
            self.assertFalse(p.with_name(p.name+".part").exists())

    def test_no_retry_on_rate_limit(self):
        with tempfile.TemporaryDirectory() as d, patch.object(native,"urlopen",side_effect=HTTPError("https://example.invalid",429,"limit",{},None)) as get, patch.object(native.time,"sleep") as sleep:
            with self.assertRaises(HTTPError):
                native.download_if_needed(Path(d),"prices.parquet",1)
            self.assertEqual(get.call_count,1)
            sleep.assert_not_called()

    def test_truncated_asset_rejected(self):
        with tempfile.TemporaryDirectory() as d, patch.object(native,"urlopen",side_effect=lambda *a,**k:io.BytesIO(b"PAR1broken")), patch.object(native.time,"sleep"):
            with self.assertRaises(native.IncompleteAsset):
                native.download_if_needed(Path(d),"prices.parquet",1,expected_size=16)
            self.assertFalse((Path(d)/"prices.parquet").exists())

    def test_release_changed_mid_download_never_replaces_cache(self):
        assets={"prices.parquet":1,"membership_intervals.parquet":1,"recycled_tickers.csv":1}
        before={k:dict(id=i,size=16,updated_at="old",state="uploaded") for i,k in enumerate(assets)}
        after={k:dict(v) for k,v in before.items()}
        after["prices.parquet"]["id"]=100
        def download(folder,name,*args,**kwargs):
            p=folder/name
            p.write_bytes(b"new")
            return p
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            p=folder/"prices.parquet"
            p.write_bytes(b"old")
            with patch.object(native,"ASSETS",assets),patch.object(native,"remote_assets",side_effect=[before,after]),patch.object(native,"download_if_needed",side_effect=download):
                with self.assertRaisesRegex(ValueError,"Release changed"):
                    native.verified_release_bundle(folder)
            self.assertEqual(p.read_bytes(),b"old")
            self.assertFalse((folder/"verified_release_bundle.json").exists())

def fixture(folder,actual,target,bridge=False,missing_day=False):
    folder.mkdir(exist_ok=True,parents=True)
    cal=xcals.get_calendar("XNYS")
    days=[s.strftime("%Y-%m-%d") for s in cal.sessions_in_range(actual-dt.timedelta(days=120),actual)][-60:]
    if missing_day:
        days[10]=days[9]
    with (folder/"sp500_pit_daily.csv").open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=["date"])
        w.writeheader()
        w.writerows({"date":d} for d in days)
    with (folder/"sp500_pit_windows.csv").open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=["sessions","asof","status"])
        w.writeheader()
        w.writerows(dict(sessions=n,asof=actual.isoformat(),status="HIGH_COVERAGE_PROVISIONAL") for n in [1,5,10,20,60])
    (folder/"sp500_pit_missing.csv").write_text("date,ticker,reason\n")
    (folder/"sp500_pit_quality_report.txt").write_text("Synthetic fixture")
    freshness="DATE_MATCHED" if actual==target else "STALE_BEFORE_REQUESTED_DATE"
    (folder/"sp500_pit_update_status.txt").write_text("FRESHNESS: "+freshness+("\nBRIDGE: YAHOO_ADJUSTED_RETURN_ONE_SESSION" if bridge else ""))

class PublishTests(unittest.TestCase):
    target=dt.date(2026,12,4)
    def test_calendar_holiday_and_early_close(self):
        utc=dt.timezone.utc
        self.assertEqual(cloud.last_expected_us_session(dt.datetime(2026,11,26,23,tzinfo=utc)),dt.date(2026,11,25))
        self.assertEqual(cloud.last_expected_us_session(dt.datetime(2026,11,27,17,59,tzinfo=utc)),dt.date(2026,11,25))
        self.assertEqual(cloud.last_expected_us_session(dt.datetime(2026,11,27,18,1,tzinfo=utc)),dt.date(2026,11,27))

    def test_lag_uses_trading_sessions(self):
        self.assertEqual(cloud.session_lag(dt.date(2026,11,25),dt.date(2026,11,27)),1)
        with self.assertRaises(ValueError):
            cloud.session_lag(dt.date(2026,11,26),dt.date(2026,11,27))

    def test_validated_lagged_candidate(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            fixture(p,dt.date(2026,12,3),self.target)
            report=cloud.validated_candidate(p,self.target)
            self.assertEqual(report["lag_trading_sessions"],1)
            self.assertEqual(report["asof_actual"],"2026-12-03")
            self.assertEqual(report["target_trade_date"],"2026-12-04")

    def test_incomplete_window_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            fixture(p,self.target,self.target,missing_day=True)
            with self.assertRaises(ValueError):
                cloud.validated_candidate(p,self.target)

    def exercise(self,old_date,native_date,bridge_ok=False,native_failure=False):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            out=p/"public"
            out.mkdir()
            old={"asof_actual":old_date,"bridged_last_session":False}
            (out/"latest.json").write_text(json.dumps(old))
            initial=(out/"latest.json").read_bytes()
            def run(args):
                folder=Path(args[args.index("--outdir")+1])
                if "bridge_latest_session.py" in args[1]:
                    if bridge_ok:
                        fixture(folder,self.target,self.target,bridge=True)
                        return 0
                    # Simulate a bridge that corrupted its scratch outputs.
                    (folder/"sp500_pit_daily.csv").write_text("broken")
                    return 1
                if native_failure:
                    return 1
                fixture(folder,native_date,self.target)
                return 0 if native_date==self.target else 2
            with patch.multiple(cloud,OUT=out,WORK=p/"work",CACHE=p/"cache"),patch.object(cloud,"last_expected_us_session",return_value=self.target),patch.object(cloud,"run",side_effect=run) as mock:
                code=cloud.main()
            return code,json.loads((out/"latest.json").read_text()),mock.call_count,(out/"latest.json").read_bytes()==initial

    def test_bridge_failure_preserves_newer_native_lagged(self):
        code,result,calls,same=self.exercise("2026-12-02",dt.date(2026,12,3))
        self.assertEqual((code,calls),(2,2))
        self.assertEqual(result["asof_actual"],"2026-12-03")
        self.assertEqual(result["lag_trading_sessions"],1)

    def test_bridge_success_publishes_current(self):
        code,result,calls,same=self.exercise("2026-12-02",dt.date(2026,12,3),bridge_ok=True)
        self.assertEqual((code,calls),(0,2))
        self.assertEqual(result["asof_actual"],"2026-12-04")
        self.assertTrue(result["bridged_last_session"])

    def test_no_multiday_bridge(self):
        code,result,calls,same=self.exercise("2026-12-01",dt.date(2026,12,2))
        self.assertEqual((code,calls),(2,1))
        self.assertEqual(result["lag_trading_sessions"],2)

    def test_total_source_failure_preserves_existing(self):
        code,result,calls,same=self.exercise("2026-12-03",dt.date(2026,12,3),native_failure=True)
        self.assertEqual((code,calls,same),(1,1,True))

    def test_no_date_regression(self):
        code,result,calls,same=self.exercise("2026-12-03",dt.date(2026,12,2))
        self.assertEqual((code,calls,same),(2,1,True))

    def test_native_current_success(self):
        code,result,calls,same=self.exercise("2026-12-03",self.target)
        self.assertEqual((code,calls),(0,1))
        self.assertEqual(result["lag_trading_sessions"],0)

if __name__=="__main__":
    unittest.main()
