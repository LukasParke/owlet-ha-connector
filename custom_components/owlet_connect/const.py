"""Constants for the Owlet Connect integration.

All endpoints, API keys and Ayla application credentials in this file were
recovered from the Owlet Android apps (Owlet Dream 3.56.1 / Owlet Care 3.25.0 /
Owlet Care+ 3.32.0).  See the reverse-engineering report for provenance.
"""

from __future__ import annotations

from dataclasses import dataclass

DOMAIN = "owlet_connect"
NAME = "Owlet Connect"
MANUFACTURER = "Owlet"
VERSION = "0.3.3"

CONFIGURATION_URL = "https://owletcare.com"

# Config entry data keys
CONF_REGION = "region"
CONF_ENABLE_AYLA = "enable_ayla"

# Options keys
CONF_LIVE_INTERVAL = "live_interval"
CONF_CLOUD_INTERVAL = "cloud_interval"
CONF_ENABLE_CLIPS = "enable_clips"

DEFAULT_ENABLE_AYLA = True
DEFAULT_ENABLE_CLIPS = True
DEFAULT_LIVE_INTERVAL = 30  # seconds
DEFAULT_CLOUD_INTERVAL = 900  # seconds
# How many days of recorded camera clips to request from the Owlet API.
CLIP_LOOKBACK_DAYS = 7
MIN_UPDATE_INTERVAL = 15
MAX_UPDATE_INTERVAL = 3600

REGION_PROD = "prod"
REGION_EU = "eu"
REGION_STAGING = "staging"
REGION_DEV = "dev"


@dataclass(frozen=True)
class OwletEnvironment:
    """Per-region configuration of the Owlet / Ayla / Firebase stack."""

    key: str
    label: str
    # Owlet REST host suffix: https://accounts{suffix}.owletdata.com/
    rest_suffix: str
    # Firebase Web API key of the corresponding Owlet Firebase project
    firebase_api_key: str
    # Ayla SSO host suffix: https://ayla-sso{suffix}.owletdata.com/mini/
    ayla_sso_suffix: str
    # Ayla "user" service (token exchange)
    ayla_user_host: str
    # Ayla "device" service (devices + properties)
    ayla_device_host: str
    # Ayla application identity (app_id / app_secret) used with provider "owl_id"
    ayla_app_id: str
    ayla_app_secret: str
    # AWS Kinesis Video region used for this environment
    kvs_region: str
    # Alternative Ayla app identities tried if the primary one is rejected by
    # token_sign_in (e.g. the Owlet Care app identity for the same Ayla cloud).
    ayla_fallback_apps: tuple[tuple[str, str], ...] = ()
    # IAM role assumed with the user's Firebase ID token (STS
    # AssumeRoleWithWebIdentity) to read camera clips from Kinesis Video.
    aws_role_arn: str = ""
    aws_region: str = "us-east-2"


ENVIRONMENTS: dict[str, OwletEnvironment] = {
    REGION_PROD: OwletEnvironment(
        key=REGION_PROD,
        label="Production (US / default)",
        rest_suffix="",
        firebase_api_key="AIzaSyDlfp3urNTbyhCtHOCxZBOjHQf4WuN_Aws",
        ayla_sso_suffix="",
        ayla_user_host="https://user-field-1a2039d9.aylanetworks.com/",
        ayla_device_host="https://ads-field-1a2039d9.aylanetworks.com/",
        ayla_app_id="owlet-dream-app-Qg-id",
        ayla_app_secret="owlet-dream-app-EoSrt1LxspaBFtRZs4OEMhG148Q",
        kvs_region="us-east-2",
        ayla_fallback_apps=(
            # Owlet Care 3.25.0 "Field / Prod" identity (phone app, same Ayla cloud)
            ("sso-prod-3g-id", "sso-prod-UEjtnPCtFfjdwIwxqnC0OipxRFU"),
        ),
        aws_role_arn="arn:aws:iam::750865101069:role/owlet-enduser-mobile-client",
        aws_region="us-east-2",
    ),
    REGION_EU: OwletEnvironment(
        key=REGION_EU,
        label="Europe",
        rest_suffix=".eu",
        firebase_api_key="AIzaSyDm6EhV70wudwN3iOSq3vTjtsdGjdFLuuM",
        ayla_sso_suffix=".eu",
        ayla_user_host="https://user-field-eu-1a2039d9.aylanetworks.com/",
        ayla_device_host="https://ads-field-eu-1a2039d9.aylanetworks.com/",
        ayla_app_id="OwletCare-Android-EU-fw-id",
        ayla_app_secret="OwletCare-Android-EU-JKupMPBoj_Npce_9a95Pc8Qo0Mw",
        kvs_region="eu-west-1",
        aws_role_arn="arn:aws:iam::186247894726:role/owlet-enduser-mobile-client",
        aws_region="eu-west-1",
    ),
    REGION_STAGING: OwletEnvironment(
        key=REGION_STAGING,
        label="Staging (internal)",
        rest_suffix=".staging",
        firebase_api_key="AIzaSyBL5_z7YazZJ7DqPFstG2ufY0wRoKEHMrk",
        ayla_sso_suffix=".staging",
        ayla_user_host="https://user-dev-1a2039d9.aylanetworks.com/",
        ayla_device_host="https://ads-dev-1a2039d9.aylanetworks.com/",
        ayla_app_id="sso-staging-5A-id",
        ayla_app_secret="sso-staging-YYP9ZgpJPzIzY-Abai7u9lMiMKY",
        kvs_region="us-east-2",
        aws_role_arn="arn:aws:iam::689691553171:role/owlet-enduser-mobile-client",
        aws_region="us-east-2",
    ),
    REGION_DEV: OwletEnvironment(
        key=REGION_DEV,
        label="Development (internal)",
        rest_suffix=".dev",
        firebase_api_key="AIzaSyAkicSeKouE_Yuq6gS9HxO5WiX9pwLENjw",
        ayla_sso_suffix=".dev",
        ayla_user_host="https://user-dev-1a2039d9.aylanetworks.com/",
        ayla_device_host="https://ads-dev-1a2039d9.aylanetworks.com/",
        ayla_app_id="owlet-dream-app-pg-id",
        ayla_app_secret="owlet-dream-app-SG90w4rdAZYtndTtTpCWJbVPkGA",
        kvs_region="us-east-2",
        aws_role_arn="arn:aws:iam::034210262611:role/owlet-enduser-mobile-client",
        aws_region="us-east-2",
    ),
}

REGION_LABELS: dict[str, str] = {key: env.label for key, env in ENVIRONMENTS.items()}
