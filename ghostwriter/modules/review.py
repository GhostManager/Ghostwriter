#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
This module contains the ``DomainReview`` class for checking domain categories and
scanner verdicts in VirusTotal.
"""

# Standard Libraries
import logging
import sys
from time import sleep

# 3rd Party Libraries
import requests

# Ghostwriter Libraries
from ghostwriter.commandcenter.models import VirusTotalConfiguration

# Disable requests warnings for things like disabling certificate checking
requests.packages.urllib3.disable_warnings()

# Using __name__ resolves to ghostwriter.modules.review
logger = logging.getLogger(__name__)


class VirusTotalRequestError(RuntimeError):
    """Raised when a VirusTotal request prevents a health update from completing."""


class DomainReview:
    """
    Pull a list of domain names and check their web reputation.

    **Parameters**

    ``domain_queryset``
        Queryset for :model:`shepherd:Domain`
    ``sleep_time_override``
        Number of seconds to sleep between VirusTotal API requests
        (overrides global configuration)
    """

    # API endpoints
    VIRUSTOTAL_BASE_API_URL = "https://www.virustotal.com/api/v3"
    CLEAN_SCANNER_VERDICTS = {"harmless", "undetected"}

    # Categories we don't want to see
    # These are lowercase to avoid inconsistencies with how each service might return the categories
    blocklist = [
        "adult/mature content",
        "bot networks",
        "extreme",
        "gambling",
        "hacking",
        "known infection source",
        "malicious outbound data/botnets",
        "malicious sources",
        "malicious sources/malnets",
        "malware",
        "malware command and control",
        "malware repository",
        "nudity",
        "phishing",
        "placeholders",
        "pornography",
        "potentially unwanted software",
        "scam/questionable/illegal",
        "spam",
        "spyware and malware",
        "suspicious",
        "violence/hate/racism",
        "weapons",
        "web ads/analytics",
    ]

    # Variables for web browsing
    session = requests.Session()

    def __init__(self, domain_queryset, sleep_time_override=None):
        # Get API configuration
        self.virustotal_config = VirusTotalConfiguration.get_solo()
        if self.virustotal_config.enable is False:
            logger.error("Tried to start a domain review without VirusTotal configured and enabled")
            sys.exit()

        self.domain_queryset = domain_queryset

        # Override globally configured sleep time
        if len(domain_queryset) == 1:
            self.sleep_time = 0
        elif sleep_time_override:
            self.sleep_time = sleep_time_override
        else:
            self.sleep_time = self.virustotal_config.sleep_time

    def get_domain_report(self, domain, ignore_case=False, subdomains=False):
        """
        Look-up the provided domain name with VirusTotal's Domains API endpoint.

        Ref: https://developers.virustotal.com/reference#domain-report

        If ``subdomains`` is set to ``True``, the function will return a list of subdomains
        from the VirusTotal Domains Relationships endpoint.

        Ref: https://developers.virustotal.com/reference#subdomains

        **Parameters**

        ``domain``
            Domain name to search
        ``ignore_case``
            Do not convert domain name to lowercase (Default: False)
        ``subdomains``
            Return a list of subdomains (Default: False)
        """
        # The VT API is case-sensitive, so domains should always be lowercase
        if not ignore_case:
            domain = domain.lower()

        if subdomains:
            virustotal_endpoint_uri = "/domains/{domain}/relationships/subdomains".format(domain=domain)
        else:
            virustotal_endpoint_uri = "/domains/{domain}".format(domain=domain)

        url = self.VIRUSTOTAL_BASE_API_URL + virustotal_endpoint_uri
        if not self.virustotal_config.enable:
            raise VirusTotalRequestError("VirusTotal is disabled in settings")

        try:
            headers = {
                "x-apikey": self.virustotal_config.api_key,
            }
            req = self.session.get(url, headers=headers)
            if not req.ok:
                # A missing domain report is recorded for that domain without stopping the batch.
                if req.status_code == 404 and not subdomains:
                    message = f"VirusTotal has no report for {domain} (HTTP 404)."
                    logger.warning(message)
                    return {"result": "not_found", "error": message}

                message = (
                    f"VirusTotal rejected the API request for {domain} "
                    f"(HTTP {req.status_code})."
                )
                if req.status_code in (401, 403):
                    message += " Check the configured API key and permissions."
                elif req.status_code == 429:
                    message += " Check the VirusTotal API quota and rate limit."
                logger.error(message)
                raise VirusTotalRequestError(message)

            vt_data = req.json()
            return {"result": "success", "data": vt_data["data"]["attributes"]}
        except VirusTotalRequestError:
            raise
        except Exception as err:
            logger.exception("Failed to contact VirusTotal")
            raise VirusTotalRequestError(
                f"VirusTotal request for {domain} failed: {err.__class__.__name__}"
            ) from err

    def check_domain_status(self):
        """
        Check the status of each domain name in the provided :model:`shepherd.Domain`
        queryset. Mark the domain as burned if a vendor has flagged it for malware or
        phishing or assigned it an undesirable category.
        """
        lab_results = {}
        for domain in self.domain_queryset:
            if domain.is_expired():
                logger.warning("Domain %s is expired, so skipped it", domain.name)
                continue

            logger.info("Starting domain category update for %s", domain.name)
            if domain.last_health_check:
                logger.info("Domain has a prior health check-up date: %s", domain.last_health_check)
            else:
                logger.info("No prior health check; domain purchased on %s", domain.creation)
            logger.info("Domain is currently considered to be %s", domain.health_status)

            vt_results = self.get_domain_report(domain.name)
            if vt_results["result"] == "not_found":
                lab_results[domain.id] = {"domain": domain, "error": vt_results["error"]}
                sleep(self.sleep_time)
                continue

            logger.info("Received results for %s from VirusTotal", domain.name)
            report = vt_results["data"]
            burned_explanations = []
            for source, category in (report.get("categories") or {}).items():
                # Some vendors return several period-separated labels in one value.
                for label in category.split("."):
                    label = label.strip()
                    if label.casefold() in self.blocklist:
                        logger.warning("%s has assigned %s an undesirable category: %s", source, domain.name, label)
                        burned_explanations.append(
                            f"{source} has assigned the domain an undesirable category: {label}."
                        )

            analysis_results = report.get("last_analysis_results") or {}
            malicious_scans = [
                f"{scanner} ({result.get('result') or 'malicious'})"
                for scanner, result in analysis_results.items()
                if result.get("category") == "malicious"
            ]
            analysis_stats = report.get("last_analysis_stats") or {}
            has_clean_scanner_verdict = any(
                (analysis_stats.get(verdict) or 0) > 0 for verdict in self.CLEAN_SCANNER_VERDICTS
            ) or any(result.get("category") in self.CLEAN_SCANNER_VERDICTS for result in analysis_results.values())
            malicious_count = max(analysis_stats.get("malicious", 0), len(malicious_scans))
            if malicious_count:
                explanation = f"{malicious_count} VirusTotal scanner(s) flagged the domain as malicious."
                burned_explanations.append("\n".join([explanation, *malicious_scans]))
                logger.warning("%s VirusTotal scanner(s) flagged %s as malicious", malicious_count, domain.name)

            suspicious_scans = [
                scanner for scanner, result in analysis_results.items() if result.get("category") == "suspicious"
            ]
            suspicious_count = max(analysis_stats.get("suspicious") or 0, len(suspicious_scans))
            if suspicious_count:
                burned_explanations.append(f"{suspicious_count} VirusTotal scanner(s) flagged the domain as suspicious.")

            lab_results[domain.id] = {
                "domain": domain,
                "vt_results": report,
                "burned_explanation": burned_explanations,
                "scanners": malicious_scans + suspicious_scans,
                "has_clean_scanner_verdict": has_clean_scanner_verdict,
            }
            sleep(self.sleep_time)
        return lab_results
