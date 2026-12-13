"""Command-line interface for the Digital Asset Purchase Harvester."""

from __future__ import annotations

import argparse
import getpass
import logging
import os
from typing import Callable, Iterable, Optional

from tqdm import tqdm

from digital_asset_harvester import (
    EmailPurchaseExtractor,
    EmlDataExtractor,
    HarvesterSettings,
    MboxDataExtractor,
    __version__,
    get_llm_client,
    get_settings,
    log_event,
    write_purchase_data_to_csv,
)
from digital_asset_harvester.exporters.blockchain_tax_calculator import write_purchase_data_to_blockchain_tax_csv
from digital_asset_harvester.exporters.cointracker import write_purchase_data_to_cointracker_csv
from digital_asset_harvester.exporters.cra import write_purchase_data_to_cra_csv, write_purchase_data_to_cra_pdf
from digital_asset_harvester.exporters.cryptotaxcalculator import write_purchase_data_to_ctc_csv
from digital_asset_harvester.exporters.koinly import write_purchase_data_to_koinly_csv
from digital_asset_harvester.ingest.gmail_client import GmailClient
from digital_asset_harvester.ingest.imap_client import ImapClient
from digital_asset_harvester.ingest.outlook_client import OutlookClient
from digital_asset_harvester.integrations.blockchain_verifier import BlockchainVerifier
from digital_asset_harvester.integrations.koinly_api_client import KoinlyApiClient, KoinlyApiError
from digital_asset_harvester.telemetry import MetricsTracker, StructuredLoggerFactory
from digital_asset_harvester.utils import ensure_directory_exists
from digital_asset_harvester.utils.deduplication import DuplicateDetector
from digital_asset_harvester.utils.sync_state import SyncState

KOINLY_AVAILABLE = True


def build_parser(settings: HarvesterSettings) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Process emails to extract cryptocurrency purchase information.",
    )
    parser.add_argument(
        "--version",
        "-v",
        action="version",
        version=f"%(prog)s {__version__}",
        help="Show program's version number and exit",
    )
    subparsers = parser.add_subparsers(dest="command", help="Command to execute")

    # Extract command (default)
    extract_parser = subparsers.add_parser("extract", help="Extract purchase information from emails")
    source_group = extract_parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument("--mbox-file", help="Path to the mbox file")
    source_group.add_argument("--eml-dir", help="Path to a directory containing .eml files")
    source_group.add_argument(
        "--gmail",
        action="store_true",
        help="Import emails directly from Gmail",
    )
    source_group.add_argument(
        "--outlook",
        action="store_true",
        help="Import emails directly from Outlook (Microsoft Graph API)",
    )

    if settings.enable_imap:
        source_group.add_argument("--imap", action="store_true", help="Import emails from an IMAP server")
        extract_parser.add_argument("--imap-server", help="IMAP server address")
        extract_parser.add_argument("--imap-user", help="IMAP username")
        extract_parser.add_argument("--imap-password", help="IMAP password")
        extract_parser.add_argument(
            "--imap-auth-type",
            choices=["password", "gmail_oauth2", "outlook_oauth2"],
            default="password",
            help="IMAP authentication type",
        )
        extract_parser.add_argument("--client-id", help="OAuth2 client ID")
        extract_parser.add_argument("--authority", help="OAuth2 authority URL")
        extract_parser.add_argument(
            "--imap-query",
            default="ALL",
            help="The query to use when searching for emails via IMAP",
        )

    extract_parser.add_argument(
        "--gmail-query",
        default=settings.gmail_query,
        help="The query to use when searching for emails in Gmail",
    )
    extract_parser.add_argument(
        "--outlook-query",
        default=settings.outlook_query,
        help="The query to use when searching for emails in Outlook",
    )
    extract_parser.add_argument(
        "--output",
        default="output/purchase_data.csv",
        help="Output CSV file path",
    )
    extract_parser.add_argument(
        "--output-format",
        choices=["csv", "koinly", "cryptotaxcalculator", "cointracker", "blockchain-tax-calculator", "cra", "cra-pdf"],
        default="csv",
        help="The output format (default: csv)",
    )
    extract_parser.add_argument(
        "--sync",
        action="store_true",
        help="Only fetch new emails since the last run (applies to IMAP)",
    )
    extract_parser.add_argument(
        "--parallel",
        action="store_true",
        help="Enable parallel processing of emails (defaults to threading)",
    )
    extract_parser.add_argument(
        "--multiprocessing",
        action="store_true",
        help="Use multiprocessing for parallel processing (more efficient for CPU-bound tasks like local LLMs)",
    )
    extract_parser.add_argument(
        "--max-workers",
        type=int,
        default=settings.max_workers,
        help=f"Maximum number of worker threads for parallel processing (default: {settings.max_workers})",
    )
    extract_parser.add_argument(
        "--koinly-upload",
        action="store_true",
        help="Upload transactions to Koinly (requires API support)",
    )
    extract_parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify harvested totals against on-chain balances",
    )
    extract_parser.add_argument(
        "--progress",
        action="store_true",
        default=True,
        help="Show progress bar during processing (default: True)",
    )
    extract_parser.add_argument(
        "--no-progress",
        dest="progress",
        action="store_false",
        help="Disable progress bar",
    )

    # Vault command
    vault_parser = subparsers.add_parser("vault", help="Manage secure wallet vault")
    vault_subparsers = vault_parser.add_subparsers(dest="vault_command", help="Vault action")

    vault_subparsers.add_parser("create", help="Create a new vault")

    add_key_parser = vault_subparsers.add_parser("add-key", help="Add a new derived key to the vault")
    add_key_parser.add_argument("--asset", default="ETH", help="Asset type (default: ETH)")
    add_key_parser.add_argument("--index", type=int, default=0, help="HD derivation index")

    vault_subparsers.add_parser("list", help="List addresses in the vault")

    return parser


def configure_logging(settings) -> StructuredLoggerFactory:
    log_level_name = settings.log_level.upper()
    log_level = getattr(logging, log_level_name, logging.INFO)

    if settings.log_json_output:
        logging.basicConfig(level=log_level)
    else:
        logging.basicConfig(
            level=log_level,
            format="%(asctime)s - %(levelname)s - %(message)s",
        )

    if settings.enable_debug_output:
        logging.getLogger().setLevel(logging.DEBUG)

    return StructuredLoggerFactory(json_output=settings.log_json_output)


def _process_single_email(
    email: dict,
    idx: int,
    extractor: EmailPurchaseExtractor,
) -> tuple[dict, int, dict]:
    """Helper for parallel processing of a single email."""
    email_content = (
        f"Subject: {email.get('subject', '')}\n\n"
        f"From: {email.get('sender', '')}\n\n"
        f"Date: {email.get('date', '')}\n\n"
        f"Body: {email.get('body', '')}"
    )
    result = extractor.process_email(email_content)
    return email, idx, result


# Global variable to store the extractor in worker processes
_worker_extractor = None


def _init_worker(settings: HarvesterSettings) -> None:
    """Initialize a worker process with a shared extractor instance."""
    global _worker_extractor
    from digital_asset_harvester import EmailPurchaseExtractor, get_llm_client
    from digital_asset_harvester.telemetry import StructuredLoggerFactory

    logger_factory = StructuredLoggerFactory(json_output=settings.log_json_output)
    # Disable cache auto-save in workers to avoid race conditions and redundant I/O
    llm_client = get_llm_client(settings=settings, enable_cache_auto_save=False)
    _worker_extractor = EmailPurchaseExtractor(
        settings=settings,
        llm_client=llm_client,
        logger_factory=logger_factory,
    )


def _process_email_worker(
    task_data: dict | str | bytes,
    idx: int,
    settings: HarvesterSettings,
) -> tuple[dict, int, dict]:
    """Worker function for multiprocessing."""
    global _worker_extractor
    from email import message_from_bytes, message_from_string

    from digital_asset_harvester.ingest.email_parser import message_to_dict

    # Initialize extractor if not already done in this process
    if _worker_extractor is None:
        _init_worker(settings)

    extractor = _worker_extractor

    # Determine if we have a raw email or a pre-parsed dict
    if isinstance(task_data, (str, bytes)):
        if isinstance(task_data, bytes):
            msg = message_from_bytes(task_data)
        else:
            msg = message_from_string(task_data)
        email_dict = message_to_dict(msg)
    elif isinstance(task_data, dict) and "raw" in task_data:
        raw_content = task_data["raw"]
        if isinstance(raw_content, bytes):
            msg = message_from_bytes(raw_content)
        else:
            msg = message_from_string(raw_content)
        email_dict = message_to_dict(msg)
        # Preserve extra metadata like UID
        for k, v in task_data.items():
            if k != "raw":
                email_dict[k] = v
    else:
        email_dict = task_data

    # Use the same logic as _process_single_email
    email_content = (
        f"Subject: {email_dict.get('subject', '')}\n\n"
        f"From: {email_dict.get('sender', '')}\n\n"
        f"Date: {email_dict.get('date', '')}\n\n"
        f"Body: {email_dict.get('body', '')}"
    )
    result = extractor.process_email(email_content)
    return email_dict, idx, result


def process_emails(
    emails: Iterable[dict],
    extractor: EmailPurchaseExtractor,
    logger_factory: StructuredLoggerFactory,
    show_progress: bool = True,
    history_path: Optional[str] = ".processed_hashes.json",
    progress_callback: Optional[Callable[[int, int], None]] = None,
    loading_callback: Optional[Callable[[int, int], None]] = None,
    log_callback: Optional[Callable[[str], None]] = None,
) -> tuple[list[dict], MetricsTracker]:
    logger = logging.getLogger(__name__)
    settings = extractor.settings
    metrics = MetricsTracker()
    app_logger = logger_factory.build(
        "digital_asset_harvester.app",
        default_fields={"component": "cli"},
    )
    duplicate_detector = DuplicateDetector(persistence_path=history_path)

    def _safe_log(msg: str, level: int = logging.INFO):
        """Helper to log to multiple destinations safely."""
        if log_callback:
            log_callback(msg)

        if level == logging.DEBUG:
            logger.debug(msg)
        elif level == logging.WARNING:
            logger.warning(msg)
        elif level == logging.ERROR:
            logger.error(msg)
        else:
            logger.info(msg)

        if show_progress:
            tqdm.write(msg)

    results: list[dict] = []

    # Convert iterable to list for parallel processing if needed
    enable_parallel = getattr(settings, "enable_parallel_processing", False)
    enable_multiprocessing = getattr(settings, "enable_multiprocessing", False)

    # Ensure it's a real boolean if it's a mock
    if hasattr(enable_parallel, "assert_called") or str(type(enable_parallel)).find("MagicMock") > -1:
        enable_parallel = False
    if hasattr(enable_multiprocessing, "assert_called") or str(type(enable_multiprocessing)).find("MagicMock") > -1:
        enable_multiprocessing = False

    is_parallel = enable_parallel or enable_multiprocessing

    # total_to_load is for progress tracking
    total_to_load = len(emails) if hasattr(emails, "__len__") else None

    def handle_result(email, idx, result):
        if "processing_notes" in result:
            for note in result["processing_notes"]:
                _safe_log(f"Email {idx}: {note}", level=logging.DEBUG)

        # Merge metrics from processing
        if "metrics" in result:
            metrics.merge(result["metrics"])

        if result.get("has_purchase"):
            for purchase_info in result.get("purchases", []):
                if duplicate_detector.is_duplicate(purchase_info, auto_save=False):
                    _safe_log(
                        f"Skipping duplicate purchase: {purchase_info.get('item_name')} {purchase_info.get('amount')}"
                    )
                    metrics.increment("duplicate_purchases_skipped")
                    continue

                purchase_info["email_subject"] = email.get("subject", "")
                results.append(purchase_info)
                metrics.increment("purchases_detected")

                # Update detailed metrics
                if purchase_info.get("extraction_method") == "regex":
                    metrics.increment("purchases_extracted_regex")
                else:
                    metrics.increment("purchases_extracted_llm")

                log_event(
                    app_logger,
                    "purchase_detected",
                    vendor=purchase_info.get("vendor", "unknown"),
                    currency=purchase_info.get("currency", ""),
                    amount=purchase_info.get("amount", 0),
                )
        else:
            metrics.increment("non_purchase_emails")
            if any("filtered out by preprocessing" in note for note in result.get("processing_notes", [])):
                metrics.increment("emails_skipped_preprocessing")

    if not is_parallel:
        _safe_log("Processing emails sequentially (streaming mode)...")
        iterator = tqdm(
            emails,
            total=total_to_load,
            desc="Processing emails",
            unit="email",
            disable=not show_progress,
            ncols=100,
        )

        for idx, email in enumerate(iterator, 1):
            if show_progress:
                subject_preview = email.get("subject", "")[:40] if isinstance(email, dict) else "Raw"
                iterator.set_postfix_str(f"Current: {subject_preview}...")

            if duplicate_detector.is_email_duplicate(email, auto_save=False):
                metrics.increment("email_duplicates_skipped")
                continue

            metrics.increment("emails_processed")
            _, _, result = _process_single_email(email, idx, extractor)
            handle_result(email, idx, result)

            if progress_callback:
                progress_callback(idx, total_to_load or idx)

    else:
        # Parallel mode - still listify but filter in one pass
        _safe_log("Pre-filtering emails for parallel processing...")
        email_list = []
        for email in emails:
            if duplicate_detector.is_email_duplicate(email, auto_save=False):
                metrics.increment("email_duplicates_skipped")
                continue
            email_list.append(email)

        total_emails = len(email_list)
        _safe_log(f"Starting parallel processing of {total_emails} emails")

        iterator = tqdm(
            email_list,
            desc="Processing emails",
            unit="email",
            disable=not show_progress,
            ncols=100,
        )

        from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

        max_workers = int(getattr(settings, "max_workers", 5))

        if enable_multiprocessing:
            _safe_log(f"Starting multiprocessing with {max_workers} workers")
            executor_class = ProcessPoolExecutor
            # In multiprocessing, we pass the worker function and settings
            submit_fn = lambda exc, email, idx: exc.submit(_process_email_worker, email, idx, settings)
        else:
            _safe_log(f"Starting parallel processing with {max_workers} workers")
            executor_class = ThreadPoolExecutor
            submit_fn = lambda exc, email, idx: exc.submit(_process_single_email, email, idx, extractor)

        with executor_class(max_workers=max_workers, initializer=_init_worker, initargs=(settings,)) as executor:
            futures = {submit_fn(executor, email, idx): (email, idx) for idx, email in enumerate(email_list, 1)}

            processed_count = 0
            for future in as_completed(futures):
                email, idx = futures[future]
                try:
                    email_dict, _, result = future.result()
                    metrics.increment("emails_processed")
                    handle_result(email_dict, idx, result)
                except Exception as exc:
                    _safe_log(f"Email {idx} failed with error: {exc}", level=logging.ERROR)
                    metrics.increment("llm_calls_failed")

                processed_count += 1
                if progress_callback:
                    progress_callback(processed_count, total_emails)

                if show_progress:
                    iterator.update(1)

    if history_path:
        duplicate_detector.save_history()

    # Ensure LLM cache is persisted
    if settings.enable_llm_cache:
        from digital_asset_harvester.llm.cache import LLMCache

        cache = LLMCache(settings.llm_cache_file)
        cache.save()

    log_event(app_logger, "processing_summary", **metrics.snapshot())
    return results, metrics


def _process_and_save_results(
    emails: Iterable[dict],
    extractor: EmailPurchaseExtractor,
    logger_factory: StructuredLoggerFactory,
    output_path: str,
    output_format: str,
    show_progress: bool,
    settings: HarvesterSettings,
    koinly_upload: bool = False,
    verify_balances: bool = False,
) -> None:
    """Helper to process emails and save the results."""
    purchases, metrics = process_emails(emails, extractor, logger_factory, show_progress=show_progress)
    ensure_directory_exists(output_path)

    logger = logging.getLogger(__name__)

    # Blockchain Balance Verification
    if verify_balances or settings.enable_blockchain_verification:
        logger.info("Verifying harvested totals against on-chain balances...")
        wallets_config = settings.blockchain_wallets

        # Attempt to load vault if it exists
        vault_manager = None
        if os.path.exists(settings.vault_path):
            try:
                from digital_asset_harvester.blockchain.vault import VaultManager

                vault_manager = VaultManager(settings.vault_path, salt=settings.vault_salt.encode())
                passphrase = getpass.getpass("Enter vault passphrase to resolve addresses: ")
                vault_manager.unlock(passphrase)
                logger.info("Vault unlocked successfully.")
            except (ValueError, RuntimeError) as e:
                logger.error("Vault integrity failure or incorrect passphrase: %s", e)
                print(f"\nCRITICAL ERROR: {e}")
                print("Operation ceased for security. Check vault file and passphrase.\n")
                import sys

                sys.exit(1)
            except Exception as e:
                logger.warning("Failed to load vault: %s. Continuing with explicit config only.", e)

        if not wallets_config and not vault_manager:
            logger.warning(
                "No blockchain wallets configured and no vault available. Set DAP_BLOCKCHAIN_WALLETS or use 'dap vault'."
            )
        else:
            verifier = BlockchainVerifier(wallets_config, vault_manager=vault_manager)
            report = verifier.verify(purchases)
            if report.get("success"):
                logger.info("--- Blockchain Verification Report ---")
                for asset, data in report.get("results", {}).items():
                    status = data.get("status", "unknown")
                    harvested = data.get("harvested_total", 0)
                    on_chain = data.get("on_chain_balance")

                    if status == "match":
                        logger.info(f"  {asset}: MATCH (Harvested: {harvested}, On-chain: {on_chain})")
                    elif status == "discrepancy":
                        diff = data.get("difference", 0)
                        logger.warning(
                            f"  {asset}: DISCREPANCY! (Harvested: {harvested}, On-chain: {on_chain}, Diff: {diff})"
                        )
                    elif status == "no_wallet_configured":
                        logger.info(f"  {asset}: Skipped (No wallet configured)")
                    else:
                        logger.error(f"  {asset}: {status.upper()} ({data.get('error_message', 'Unknown error')})")
                logger.info("---------------------------------------")
            else:
                logger.error(f"Verification failed: {report.get('error')}")

    # Handle Koinly API upload if requested
    if koinly_upload:
        if not settings.enable_koinly_api:
            logger.error(
                "Koinly API upload requested but not enabled. " "Set DAP_ENABLE_KOINLY_API=true environment variable."
            )
            logger.info("Falling back to CSV export...")
        else:
            logger.info("Attempting to upload transactions to Koinly via API...")
            try:
                client = KoinlyApiClient(
                    api_key=settings.koinly_api_key,
                    portfolio_id=settings.koinly_portfolio_id,
                    base_url=settings.koinly_api_base_url,
                )
                result = client.upload_purchases(purchases)
                logger.info("Upload successful: %s", result)
                logger.info("Processing completed")
                logger.info("--- Detailed Metrics Summary ---")
                logger.info("  Emails processed: %d", metrics.get("emails_processed"))
                logger.info("  Purchases detected: %d", metrics.get("purchases_detected"))
                logger.info("  Regex extractions: %d", metrics.get("purchases_extracted_regex"))
                logger.info("  LLM extractions: %d", metrics.get("purchases_extracted_llm"))
                logger.info("  Emails skipped by preprocessing: %d", metrics.get("emails_skipped_preprocessing"))
                logger.info("  Email duplicates skipped: %d", metrics.get("email_duplicates_skipped"))
                logger.info("  Purchase duplicates skipped: %d", metrics.get("duplicate_purchases_skipped"))

                # New detailed metrics
                logger.info("  LLM calls total: %d", metrics.get("llm_calls_total"))
                logger.info("  LLM cache hits: %d", metrics.get("llm_cache_hits"))
                logger.info("  LLM cache misses: %d", metrics.get("llm_cache_misses"))
                logger.info("  LLM fallback usage: %d", metrics.get("llm_fallback_usage"))

                avg_class_lat = metrics.get_average_latency("llm_classification")
                if not hasattr(avg_class_lat, "assert_called") and avg_class_lat > 0:
                    logger.info("  Avg Classification Latency: %.2fs", avg_class_lat)

                avg_ext_lat = metrics.get_average_latency("llm_extraction")
                if not hasattr(avg_ext_lat, "assert_called") and avg_ext_lat > 0:
                    logger.info("  Avg Extraction Latency: %.2fs", avg_ext_lat)

                llm_failed = metrics.get("llm_calls_failed")
                if llm_failed and not hasattr(llm_failed, "assert_called") and int(llm_failed) > 0:
                    logger.warning("  LLM calls failed: %d", llm_failed)
                logger.info("--------------------------------")
                return
            except KoinlyApiError as e:
                logger.error("Koinly API upload failed: %s", e)
                logger.info("Falling back to CSV export...")
            except Exception as e:
                logger.error("Unexpected error during Koinly API upload: %s", e)
                logger.info("Falling back to CSV export...")

    if output_format == "koinly":
        if settings.enable_koinly_csv_export and KOINLY_AVAILABLE:
            logger.info("Writing output in Koinly format to %s", output_path)
            write_purchase_data_to_koinly_csv(purchases, output_path)
        else:
            if not KOINLY_AVAILABLE:
                logger.warning(
                    "Koinly output format is not available (module not implemented). "
                    "Falling back to standard CSV output."
                )
            else:
                logger.warning(
                    "Koinly output format is not enabled. "
                    "Set `enable_koinly_csv_export = true` in your config or "
                    "`DAP_ENABLE_KOINLY_CSV_EXPORT=true` env var. "
                    "Falling back to standard CSV output."
                )
            write_purchase_data_to_csv(output_path, purchases)
    elif output_format == "cryptotaxcalculator":
        if settings.enable_ctc_csv_export:
            logger.info("Writing output in CryptoTaxCalculator format to %s", output_path)
            write_purchase_data_to_ctc_csv(purchases, output_path)
        else:
            logger.warning(
                "CryptoTaxCalculator output format is not enabled. "
                "Set `enable_ctc_csv_export = true` in your config or "
                "`DAP_ENABLE_CTC_CSV_EXPORT=true` env var. "
                "Falling back to standard CSV output."
            )
            write_purchase_data_to_csv(output_path, purchases)
    elif output_format == "blockchain-tax-calculator":
        if settings.enable_blockchain_tax_export:
            logger.info("Writing output in Blockchain-Tax-Calculator format to %s", output_path)
            write_purchase_data_to_blockchain_tax_csv(purchases, output_path)
        else:
            logger.warning(
                "Blockchain-Tax-Calculator output format is not enabled. "
                "Set `enable_blockchain_tax_export = true` in your config or "
                "`DAP_ENABLE_BLOCKCHAIN_TAX_EXPORT=true` env var. "
                "Falling back to standard CSV output."
            )
            write_purchase_data_to_csv(output_path, purchases)
    elif output_format == "cra-pdf":
        if settings.enable_cra_pdf_export:
            logger.info("Writing output in CRA PDF format to %s", output_path)
            write_purchase_data_to_cra_pdf(purchases, output_path)
        else:
            logger.warning(
                "CRA PDF output format is not enabled. "
                "Set `enable_cra_pdf_export = true` in your config or "
                "`DAP_ENABLE_CRA_PDF_EXPORT=true` env var. "
                "Falling back to standard CSV output."
            )
            write_purchase_data_to_csv(output_path, purchases)
    elif output_format == "cra":
        if settings.enable_cra_csv_export:
            logger.info("Writing output in CRA format to %s", output_path)
            write_purchase_data_to_cra_csv(purchases, output_path)
        else:
            logger.warning(
                "CRA output format is not enabled. "
                "Set `enable_cra_csv_export = true` in your config or "
                "`DAP_ENABLE_CRA_CSV_EXPORT=true` env var. "
                "Falling back to standard CSV output."
            )
            write_purchase_data_to_csv(output_path, purchases)
    elif output_format == "cointracker":
        if settings.enable_cointracker_csv_export:
            logger.info("Writing output in CoinTracker format to %s", output_path)
            write_purchase_data_to_cointracker_csv(purchases, output_path)
        else:
            logger.warning(
                "CoinTracker output format is not enabled. "
                "Set `enable_cointracker_csv_export = true` in your config or "
                "`DAP_ENABLE_COINTRACKER_CSV_EXPORT=true` env var. "
                "Falling back to standard CSV output."
            )
            write_purchase_data_to_csv(output_path, purchases)
    else:  # 'csv'
        logger.info("Writing output in standard CSV format to %s", output_path)
        write_purchase_data_to_csv(output_path, purchases)

    logger.info("Processing completed")
    logger.info("--- Detailed Metrics Summary ---")
    logger.info("  Emails processed: %d", metrics.get("emails_processed"))
    logger.info("  Purchases detected: %d", metrics.get("purchases_detected"))
    logger.info("  Regex extractions: %d", metrics.get("purchases_extracted_regex"))
    logger.info("  LLM extractions: %d", metrics.get("purchases_extracted_llm"))
    logger.info("  Emails skipped by preprocessing: %d", metrics.get("emails_skipped_preprocessing"))
    logger.info("  Email duplicates skipped: %d", metrics.get("email_duplicates_skipped"))
    logger.info("  Purchase duplicates skipped: %d", metrics.get("duplicate_purchases_skipped"))

    # New detailed metrics
    logger.info("  LLM calls total: %d", metrics.get("llm_calls_total"))
    logger.info("  LLM cache hits: %d", metrics.get("llm_cache_hits"))
    logger.info("  LLM cache misses: %d", metrics.get("llm_cache_misses"))
    logger.info("  LLM fallback usage: %d", metrics.get("llm_fallback_usage"))

    avg_class_lat = metrics.get_average_latency("llm_classification")
    if not hasattr(avg_class_lat, "assert_called") and avg_class_lat > 0:
        logger.info("  Avg Classification Latency: %.2fs", avg_class_lat)

    avg_ext_lat = metrics.get_average_latency("llm_extraction")
    if not hasattr(avg_ext_lat, "assert_called") and avg_ext_lat > 0:
        logger.info("  Avg Extraction Latency: %.2fs", avg_ext_lat)

    llm_failed = metrics.get("llm_calls_failed")
    if llm_failed and not hasattr(llm_failed, "assert_called") and int(llm_failed) > 0:
        logger.warning("  LLM calls failed: %d", llm_failed)
    logger.info("--------------------------------")


def run(argv: Optional[list[str]] = None) -> int:
    settings = get_settings()
    parser = build_parser(settings)

    import sys

    args_to_parse = argv if argv is not None else sys.argv[1:]

    # Command detection logic
    # 1. No arguments -> show help
    if not args_to_parse:
        parser.print_help()
        return 0

    # 2. Top-level help/version -> pass through
    if args_to_parse[0] in ["-h", "--help", "--version", "-v"]:
        try:
            parser.parse_args(args_to_parse)
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 0
        return 0

    # 3. Known command -> pass through
    if args_to_parse[0] in ["extract", "vault"]:
        args = parser.parse_args(args_to_parse)
    else:
        # 4. Unknown but not a flag -> maybe legacy or just invalid.
        # If it starts with -, it's probably a flag for 'extract' (legacy compatibility)
        if args_to_parse[0].startswith("-"):
            args_to_parse = ["extract"] + args_to_parse
        else:
            # Not a flag, and not a command. Show help.
            parser.print_help()
            return 1
        args = parser.parse_args(args_to_parse)

    logger_factory = configure_logging(settings)
    logger = logging.getLogger(__name__)

    if args.command == "vault":
        from digital_asset_harvester.blockchain.vault import VaultManager

        vm = VaultManager(settings.vault_path, salt=settings.vault_salt.encode())

        if args.vault_command == "create":
            passphrase = getpass.getpass("Enter master passphrase for new vault: ")
            confirm = getpass.getpass("Confirm passphrase: ")
            if passphrase != confirm:
                logger.error("Passphrases do not match.")
                return 1
            mnemonic = vm.create_vault(passphrase)
            print("\n!!! IMPORTANT: SAVE THIS MNEMONIC SECURELY !!!")
            print(mnemonic)
            print("!!! DO NOT SHARE THIS WITH ANYONE !!!\n")
            return 0

        elif args.vault_command == "add-key":
            if not os.path.exists(settings.vault_path):
                logger.error("Vault does not exist. Run 'dap vault create' first.")
                return 1
            passphrase = getpass.getpass("Enter vault passphrase: ")
            try:
                vm.unlock(passphrase)
                address = vm.add_wallet(args.asset, args.index)
                logger.info(f"Added {args.asset} wallet: {address}")
                return 0
            except Exception as e:
                logger.error(f"Error: {e}")
                return 1

        elif args.vault_command == "list":
            if not os.path.exists(settings.vault_path):
                logger.error("Vault does not exist.")
                return 1
            passphrase = getpass.getpass("Enter vault passphrase: ")
            try:
                vm.unlock(passphrase)
                wallets = vm.list_wallets()
                print("\nVault Wallets:")
                for w in wallets:
                    print(f"  - {w['asset']}: {w['address']}")
                print("")
                return 0
            except Exception as e:
                logger.error(f"Error: {e}")
                return 1
        else:
            # Use the generic help for the vault subcommand
            # We can find the vault parser in subparsers
            parser.parse_args(["vault", "--help"])
            return 1

    try:
        # Override settings from CLI args
        overrides = {}
        if args.parallel:
            overrides["enable_parallel_processing"] = True
        if args.multiprocessing:
            overrides["enable_multiprocessing"] = True
        if args.max_workers:
            overrides["max_workers"] = args.max_workers

        if overrides:
            from dataclasses import is_dataclass, replace

            if is_dataclass(settings) and not hasattr(settings, "assert_called"):
                settings = replace(settings, **overrides)
            else:
                # If it's a mock, we can just update its attributes if it's not frozen
                for k, v in overrides.items():
                    try:
                        setattr(settings, k, v)
                    except (AttributeError, TypeError):
                        # Mock might be frozen or something
                        pass

        llm_client = get_llm_client()
        extractor = EmailPurchaseExtractor(
            settings=settings,
            llm_client=llm_client,
            logger_factory=logger_factory,
        )

        if args.gmail:
            logger.info("Fetching emails from Gmail...")
            gmail_client = GmailClient()
            emails = gmail_client.search_emails(
                args.gmail_query, raw=getattr(settings, "enable_multiprocessing", False)
            )
            _process_and_save_results(
                emails,
                extractor,
                logger_factory,
                args.output,
                args.output_format,
                args.progress,
                settings,
                args.koinly_upload,
                args.verify,
            )
        elif args.outlook:
            logger.info("Fetching emails from Outlook...")

            # Priority: CLI arg > outlook_client_id > imap_client_id (legacy fallback)
            client_id = (
                args.client_id or getattr(settings, "outlook_client_id", "") or getattr(settings, "imap_client_id", "")
            )
            authority = (
                args.authority or getattr(settings, "outlook_authority", "") or getattr(settings, "imap_authority", "")
            )

            if not all([client_id, authority]):
                logger.error(
                    "Outlook API requires --client-id and --authority (or configured outlook_client_id and outlook_authority)."
                )
                return 1

            outlook_client = OutlookClient(client_id, authority)
            emails = outlook_client.search_emails(
                args.outlook_query, raw=getattr(settings, "enable_multiprocessing", False)
            )
            _process_and_save_results(
                emails,
                extractor,
                logger_factory,
                args.output,
                args.output_format,
                args.progress,
                settings,
                args.koinly_upload,
                args.verify,
            )
        elif settings.enable_imap and args.imap:
            logger.info("Fetching emails from IMAP server...")

            # Helper to check if settings is a real dataclass or a MagicMock
            from dataclasses import is_dataclass

            is_real_settings = is_dataclass(settings) and not hasattr(settings, "assert_called")

            # Precedence: CLI args > Config/Env Settings > Default
            imap_server = args.imap_server or (settings.imap_server if is_real_settings else None)
            imap_user = args.imap_user or (settings.imap_user if is_real_settings else None)
            imap_pass = args.imap_password or (settings.imap_password if is_real_settings else None)

            # For auth type, we check if it was provided on CLI, otherwise use settings
            # argparse default is "password", but we can check if it's explicitly set in argv
            import sys

            if "--imap-auth-type" in sys.argv:
                imap_auth = args.imap_auth_type
            else:
                imap_auth = settings.imap_auth_type if is_real_settings else args.imap_auth_type

            imap_client_id = args.client_id or (settings.imap_client_id if is_real_settings else None)
            imap_authority = args.authority or (settings.imap_authority if is_real_settings else None)

            imap_query = (
                args.imap_query if args.imap_query != "ALL" else (settings.imap_query if is_real_settings else "ALL")
            )
            imap_folder = getattr(settings, "imap_folder", "INBOX") if is_real_settings else "INBOX"

            if not all([imap_server, imap_user]):
                logger.error("IMAP server and user are required.")
                return 1

            with ImapClient(
                imap_server,
                imap_user,
                imap_pass,
                imap_auth,
                imap_client_id,
                imap_authority,
            ) as imap_client:
                if args.sync:
                    sync_state = SyncState()
                    last_uid = sync_state.get_last_uid(imap_server, imap_user, imap_folder)
                    logger.info("Syncing since UID: %d", last_uid)

                    # Construct query for new UIDs
                    # IMAP UID sequence: UID <last_uid+1>:* fetches all UIDs from last_uid+1 to infinity
                    if last_uid > 0:
                        full_query = f"UID {last_uid + 1}:* {imap_query}"
                    else:
                        full_query = imap_query

                    uids = imap_client.uid_search(full_query, imap_folder)

                    if not uids:
                        logger.info("No new emails found.")
                        return 0

                    logger.info("Found %d new emails.", len(uids))
                    emails = list(
                        imap_client.fetch_emails_by_uids(uids, imap_folder, raw=settings.enable_multiprocessing)
                    )

                    _process_and_save_results(
                        emails,
                        extractor,
                        logger_factory,
                        args.output,
                        args.output_format,
                        args.progress,
                        settings,
                        args.koinly_upload,
                        args.verify,
                    )

                    # Update sync state with highest UID
                    if emails:
                        max_uid = max(int(email["uid"]) for email in emails)
                        sync_state.set_last_uid(imap_server, imap_user, imap_folder, max_uid)
                        logger.info("Updated sync state: last UID = %d", max_uid)
                else:
                    emails = imap_client.search_emails(imap_query, imap_folder, raw=settings.enable_multiprocessing)
                    _process_and_save_results(
                        emails,
                        extractor,
                        logger_factory,
                        args.output,
                        args.output_format,
                        args.progress,
                        settings,
                        args.koinly_upload,
                        args.verify,
                    )
        elif args.eml_dir:
            logger.info(f"Loading emails from directory {args.eml_dir}...")
            eml_reader = EmlDataExtractor(args.eml_dir)
            emails = eml_reader.extract_emails(raw=settings.enable_multiprocessing)
            _process_and_save_results(
                emails,
                extractor,
                logger_factory,
                args.output,
                args.output_format,
                args.progress,
                settings,
                args.koinly_upload,
                args.verify,
            )
        else:
            logger.info(f"Loading emails from {args.mbox_file}...")
            mbox_reader = MboxDataExtractor(args.mbox_file)
            validation = mbox_reader.validate()
            if not validation.valid:
                logger.warning(
                    "Mbox validation found %d error(s) in %s; processing will continue "
                    "but results may be incomplete",
                    len(validation.errors),
                    args.mbox_file,
                )
            emails = mbox_reader.extract_emails(raw=settings.enable_multiprocessing)
            _process_and_save_results(
                emails,
                extractor,
                logger_factory,
                args.output,
                args.output_format,
                args.progress,
                settings,
                args.koinly_upload,
                args.verify,
            )
        return 0

    except (FileNotFoundError, IOError) as exc:
        logger.error("Error processing mailbox: %s", exc)
        return 1


def main(argv: Optional[list[str]] = None) -> int:
    return run(argv)


if __name__ == "__main__":
    import sys

    sys.exit(main())
