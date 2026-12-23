"""Shared test fixtures for Owlet Connect tests."""

from __future__ import annotations

import asyncio
import json

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(request):
    """Allow Home Assistant to load custom_components.owlet_connect.

    Tests that use Home Assistant's ``recorder_mock`` need the recorder
    database configured before the ``hass`` fixture starts, so resolve the
    recorder fixture first for those tests.
    """
    if "recorder_mock" in request.fixturenames:
        request.getfixturevalue("recorder_mock")
    request.getfixturevalue("enable_custom_integrations")
    yield


@pytest.fixture
async def api_session(aioclient_mock):
    """aiohttp ClientSession whose transport is the aioclient_mock mocker."""
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    yield session
    await session.close()


# ---------------------------------------------------------------------------
# Shared sample payloads (shapes follow the JSON keys recovered from the apps)
# ---------------------------------------------------------------------------
ACCOUNT = {
    "email": "test@example.com",
    "givenName": "Test",
    "familyName": "Parent",
    "phoneNumber": None,
}

# Real Owlet v2 profile payloads have no "id" field: the profile id is the
# last segment of the resource-style "name" field
# ("accounts/{accountKey}/profiles/{profileId}") and the display name comes
# from givenName / firstName.
PROFILES = [
    {
        "name": "accounts/acct-key-1/profiles/profile-1",
        "givenName": "Emma",
        "profileType": "CHILD",
        "birthdate": "2026-08-01",
        "dueDate": None,
        "isFirstChild": True,
        "gender": "FEMALE",
        "nicuStay": False,
        "races": [],
        "relationship": "DAUGHTER",
        "weight": 7.2,
        "shouldDisplayCarousel": False,
    }
]

SERVICES = [
    {
        "serviceType": "SERVICE_TYPE_SOCK",
        "device": {"dsn": "A1B2C3D4", "firmwareVersion": "2.1.0", "deviceType": "DreamSock"},
        "displayName": "Emma's Sock",
        "name": "accounts/acct-key-1/services/service-1",
        "profiles": ["accounts/acct-key-1/profiles/profile-1"],
    },
    {
        "serviceType": "SERVICE_TYPE_CAMERA",
        "device": {
            "dsn": "OC0982091907118",
            "firmwareVersion": "4.2.40",
            "deviceType": "DEVICE_TYPE_CAMERA",
        },
        "displayName": "Baby Surveillance",
        "name": "accounts/acct-key-1/services/service-camera-1",
        "profiles": ["accounts/acct-key-1/profiles/profile-1"],
    },
]

# GET v2/accounts/{uid}/profiles/{pid}/clips response (timestamps use the
# "+0000" offset format the Owlet apps parse with SimpleDateFormat).
CLIPS = [
    {
        "name": "accounts/acct-key-1/profiles/profile-1/clips/clip-1",
        "profile": "accounts/acct-key-1/profiles/profile-1",
        "service": "accounts/acct-key-1/services/service-camera-1",
        "kinesisVideoStream": "emma-camera-stream-1",
        "startTime": "2026-12-22T09:50:00+0000",
        "endTime": "2026-12-22T09:50:30+0000",
        "expireTime": "2027-01-20T09:50:30+0000",
        "isPremium": False,
        "event": {
            "name": "accounts/acct-key-1/profiles/profile-1/events/event-1",
            "profile": "accounts/acct-key-1/profiles/profile-1",
            "service": "accounts/acct-key-1/services/service-camera-1",
            "deviceType": "DEVICE_TYPE_CAMERA",
            "serviceType": "SERVICE_TYPE_CAMERA",
            "profileType": "PROFILE_TYPE_CHILD",
            "eventType": "EVENT_TYPE_SERVICE_CAMERA_MOTION",
            "startTime": "2026-12-22T09:50:00+0000",
            "createTime": "2026-12-22T09:50:05+0000",
        },
    },
    {
        "name": "accounts/acct-key-1/profiles/profile-1/clips/clip-2",
        "profile": "accounts/acct-key-1/profiles/profile-1",
        "service": "accounts/acct-key-1/services/service-camera-1",
        "kinesisVideoStream": "emma-camera-stream-2",
        "startTime": "2026-12-22T10:00:00+0000",
        "endTime": "2026-12-22T10:00:30+0000",
        "expireTime": "2027-01-20T10:00:30+0000",
        "isPremium": True,
        "event": {
            "name": "accounts/acct-key-1/profiles/profile-1/events/event-2",
            "profile": "accounts/acct-key-1/profiles/profile-1",
            "service": "accounts/acct-key-1/services/service-camera-1",
            "deviceType": "DEVICE_TYPE_CAMERA",
            "serviceType": "SERVICE_TYPE_CAMERA",
            "profileType": "PROFILE_TYPE_CHILD",
            "eventType": "EVENT_TYPE_SERVICE_CAMERA_CRYING",
            "startTime": "2026-12-22T10:00:00+0000",
            "createTime": "2026-12-22T10:00:05+0000",
        },
    },
]

DEVICES = [{"dsn": "A1B2C3D4", "firmwareVersion": "2.1.0"}]

INSIGHTS = {
    "morningReports": [
        {
            "reportDateStart": "2026-12-20",
            "reportDateEnd": "2026-12-21",
            "sleepGrade": "OKAY",
            "totalSleepMinutes": 500,
        },
        {
            "reportDateStart": "2026-12-21",
            "reportDateEnd": "2026-12-22",
            "defaultWindow": False,
            "defaultWindowStart": "19:00:00",
            "nightWindowStart": "19:30:00",
            "nightWindowEnd": "07:00:00",
            "sleepGrade": "RESTFUL",
            "totalSleepMinutes": 612,
            "wakings": 3,
            "sleepStateDurationsMinutes": {"0": 10, "1": 25, "8": 300, "15": 287},
            "longestSleepSegmentMinutes": 240,
            "funInsight": "fun",
            "sleepInsight": "Slept soundly",
            "sleepInsightTitle": "Great night",
            "sleepPositionInsight": "Back sleeper",
        },
    ],
    "sleepSummary": {
        "nightWindowStart": "19:30:00",
        "nightWindowEnd": "07:00:00",
        "sleepGradeInsight": "Consistent nights",
        "nightDurationInsights": {"trendInsight": "Steady", "weeklyAvg": 600},
        "nightRoutineInsights": {
            "coreSleepOnsetTimeAvg": "20:00:00",
            "trendInsight": "Earlier",
            "weeklyTrend": "earlier",
        },
        "nightStretchInsights": {"stretchDurationAvg": 300, "trendInsight": "Longer"},
        "nightWakingsInsights": {"wakingsAvg": 2, "trendInsight": "Fewer"},
        "nightSleepCycleInsights": {
            "awakePercentageAvg": 4,
            "awakeCumulativeMinutesAvg": 25,
            "lightPercentageAvg": 50,
            "lightCumulativeMinutesAvg": 300,
            "deepPercentageAvg": 46,
            "deepCumulativeMinutesAvg": 275,
            "trendInsight": "More deep",
        },
        "sevenNight": [],
    },
    "healthSummary": {
        "todaysSummary": "Doing great",
        "sockWearingScore": 92,
        "ageInWeeks": 20,
        "pulseRateInsights": {
            "funInsight": "fun hr",
            "comparativeInsight": "comp hr",
            "trendInsight": "AVERAGE",
            "weeklyAvg": 112,
        },
        "oxygenInsights": {
            "funInsight": "fun ox",
            "comparativeInsight": "comp ox",
            "trendInsight": "HIGH",
            "weeklyAvg": 97,
        },
        "comfortTemperatureInsights": {"weeklyReport": {}, "trendInsight": "AVERAGE"},
        "movementInsights": {"weeklyReport": {}, "trendInsight": "AVERAGE"},
        "sevenDay": [],
    },
    "cameraSummary": {
        "environmentInsight": "Comfy room",
        "temperatureUnit": "F",
        "roomTemperatureInsights": {
            "historyInsight": "Stable",
            "hourlyHistory": [
                {"dateTime": "2026-12-22T08:00:00Z", "value": 70.0},
                {"dateTime": "2026-12-22T09:00:00Z", "value": 71.0},
            ],
            "trendInsight": "AVERAGE",
            "weeklyMin": 66.0,
            "weeklyMinCondition": "COOL",
            "weeklyMax": 74.0,
            "weeklyMaxCondition": "IN_RANGE",
            "weeklyAvg": 70.5,
            "weeklyAvgCondition": "IN_RANGE",
            "historyAvg": 70.1,
            "historyAvgCondition": "IN_RANGE",
        },
        "roomHumidityInsights": {
            "historyInsight": "Dry",
            "hourlyHistory": [
                {"dateTime": "2026-12-22T08:00:00Z", "value": 42.0},
                {"dateTime": "2026-12-22T09:00:00Z", "value": 43.0},
            ],
            "trendInsight": "LOW",
            "weeklyMin": 30.0,
            "weeklyMinCondition": "DRY",
            "weeklyMax": 55.0,
            "weeklyMaxCondition": "IN_RANGE",
            "weeklyAvg": 42.0,
            "weeklyAvgCondition": "IN_RANGE",
            "historyAvg": 41.0,
            "historyAvgCondition": "IN_RANGE",
        },
        "roomNoiseInsights": {
            "historyInsight": "Quiet",
            "hourlyHistory": [
                {"dateTime": "2026-12-22T08:00:00Z", "value": 37.0},
                {"dateTime": "2026-12-22T09:00:00Z", "value": 38.0},
            ],
            "trendInsight": "LOW",
            "weeklyMin": 28.0,
            "weeklyMinCondition": "WHISPER",
            "weeklyMax": 60.0,
            "weeklyMaxCondition": "LOUD",
            "weeklyAvg": 37.5,
            "weeklyAvgCondition": "QUIET",
            "historyAvg": 36.0,
            "historyAvgCondition": "QUIET",
        },
        "sevenDay": [
            {
                "summaryDate": "2026-12-20",
                "dayLabelAbbreviated": "Sat",
                "roomTemperature": {"min": 65.0, "max": 73.0, "avg": 69.0, "condition": "COOL"},
                "roomHumidity": {"min": 31.0, "max": 50.0, "avg": 40.0, "condition": "IN_RANGE"},
                "roomNoise": {"min": 27.0, "max": 58.0, "avg": 36.0, "condition": "QUIET"},
            },
            {
                "summaryDate": "2026-12-21",
                "dayLabelAbbreviated": "Sun",
                "roomTemperature": {"min": 66.0, "max": 74.0, "avg": 71.0, "condition": "IN_RANGE"},
                "roomHumidity": {"min": 30.0, "max": 55.0, "avg": 43.0, "condition": "IN_RANGE"},
                "roomNoise": {"min": 28.0, "max": 60.0, "avg": 38.0, "condition": "QUIET"},
            },
        ],
    },
    "cryReport": {
        "name": "Emma",
        "nightWindowStart": "19:30:00",
        "nightWindowEnd": "07:00:00",
        "reportDateStart": "2026-12-21",
        "nightQuality": "Good",
        "nightQualityGrade": "A",
        "cryInsight": "Few cries",
        "cryInsightTitle": "Calm night",
        "totalCryEvents": 2,
        "quietTime": 420,
        "roomTemperature": {"min": 66.0, "avg": 70.5, "max": 74.0},
        "roomHumidity": {"min": 30.0, "avg": 42.0, "max": 55.0},
        "cryEvents": [
            {
                "startTime": "2026-12-21T22:00:00-05:00",
                "endTime": "2026-12-21T22:02:00-05:00",
                "duration": 120,
                "roomTemp": 70.0,
                "kinesisVideoStream": "emma-camera-stream-1",
            },
            {
                "startTime": "2026-12-22T03:00:00-05:00",
                "endTime": "2026-12-22T03:01:00-05:00",
                "duration": 60,
                "roomTemp": 71.0,
                "thumbnail": "ignored-thumbnail-data",
            },
        ],
    },
}

SLEEP_WINDOW = {
    "name": "Bedtime",
    "startTime": "19:45:00",
    "endTime": "07:00:00",
    "predictionId": "pred-1",
}

SLEEP_SESSIONS = {
    "owletDays": [
        {
            "nightWindowEnd": "07:00:00",
            "nightWindowStart": "19:30:00",
            "owletDate": "2026-12-20",
            "owletDateStart": "2026-12-20T19:00:00-05:00",
            "sleepCumulativeMinutes": 500,
            "sleepGraph": {"sleepStates": [], "sleepEndTime": "2026-12-21T07:00:00-05:00"},
            "sleepSessions": [
                {
                    "sleepSessionId": "s0",
                    "origin": "SOCK",
                    "userModified": False,
                    "sessionType": "NIGHT",
                    "ordinalIndex": 0,
                    "inProgress": False,
                    "startTime": "2026-12-20T20:00:00-05:00",
                    "endTime": "2026-12-21T06:30:00-05:00",
                    "sleepCumulativeMinutes": 500,
                    "combinedSessions": [],
                }
            ],
            "timeZone": "America/New_York",
        },
        {
            "nightWindowEnd": "07:00:00",
            "nightWindowStart": "19:30:00",
            "owletDate": "2026-12-21",
            "owletDateStart": "2026-12-21T19:00:00-05:00",
            "sleepCumulativeMinutes": 612,
            "sleepGraph": {"sleepStates": [], "sleepEndTime": "2026-12-22T07:00:00-05:00"},
            "sleepSessions": [
                {
                    "sleepSessionId": "s1",
                    "origin": "SOCK",
                    "userModified": False,
                    "sessionType": "NIGHT",
                    "ordinalIndex": 0,
                    "inProgress": True,
                    "startTime": "2026-12-21T20:15:00-05:00",
                    "endTime": "2026-12-22T06:45:00-05:00",
                    "sleepCumulativeMinutes": 612,
                    "combinedSessions": [],
                }
            ],
            "timeZone": "America/New_York",
        },
    ]
}

AYLA_DEVICES = [
    {
        "device": {
            "dsn": "A1B2C3D4",
            "oem_model": "SMARTSOCK3",
            "model": "SmartSock 3",
            "product_name": "Owlet Smart Sock 3",
            "sw_version": "2.1.0",
            "connection_status": "Online",
            "lan_ip": "192.168.1.50",
            "lan_enabled": True,
            "key": 12345,
            "oem": "owlet",
        }
    }
]

VITALS = {
    "ox": 98,
    "hr": 120,
    "mv": 3,
    "st": 33,
    "sc": 1,
    "bso": 1,
    "bat": 85,
    "btt": 320,
    "chg": 0,
    "aps": 0,
    "alrt": 16,
    "ota": 0,
    "srf": 1,
    "rsi": -60,
    "sb": 0,
    "ss": 8,
    "bp": 0,
    "mvb": 2,
    "oxta": 97,
    "onm": 0,
    "hw": "1.2.3",
    "mst": 1700000000,
    "bsb": 100,
    "mrs": 0,
    "pi": 12,
    "hrl": 60,
    "hrh": 180,
    "oxl": 80,
    "oxh": 100,
    "aem": 15,
    "mts": 1,
}

AYLA_PROPERTIES = [
    {
        "property": {
            "name": "REAL_TIME_VITALS",
            "value": json.dumps(VITALS),
            "data_updated_at": "2026-12-22T10:00:00Z",
            "base_type": "string",
            "read_only": True,
            "direction": "output",
        }
    },
    {
        "property": {
            "name": "APP_ACTIVE",
            "value": 1,
            "base_type": "integer",
        }
    },
    {
        "property": {
            "name": "BASE_STATION_ON_CMD",
            "value": "",
            "base_type": "string",
        }
    },
]

# Smart Sock 2 style device: individual properties instead of REAL_TIME_VITALS.
AYLA_DEVICES_V2 = [
    {
        "device": {
            "dsn": "V2SOCK01",
            "oem_model": "SMARTSOCK2",
            "model": "SmartSock 2",
            "product_name": "Owlet Smart Sock 2",
            "sw_version": "1.4.2",
            "connection_status": "Online",
            "key": 22222,
            "oem": "owlet",
        }
    }
]

AYLA_PROPERTIES_V2 = [
    {"property": {"name": "HEART_RATE", "value": 118, "data_updated_at": "2026-12-22T10:00:00Z"}},
    {"property": {"name": "OXYGEN_LEVEL", "value": 97, "data_updated_at": "2026-12-22T10:00:05Z"}},
    {"property": {"name": "BATT_LEVEL", "value": 64, "data_updated_at": "2026-12-22T09:59:00Z"}},
    {"property": {"name": "MOVEMENT", "value": 2}},
    {"property": {"name": "CHARGE_STATUS", "value": 0}},
    {"property": {"name": "BASE_STATION_ON", "value": 1}},
    {"property": {"name": "SOCK_CONNECTION", "value": 1}},
    {"property": {"name": "OTA_STATUS", "value": 0}},
    {"property": {"name": "BLE_RSSI", "value": -70}},
    {"property": {"name": "oem_sock_version", "value": "1.4.2"}},
    {"property": {"name": "LOW_OX_ALRT", "value": 0}},
    {"property": {"name": "HIGH_OX_ALRT", "value": 0}},
    {"property": {"name": "LOW_HR_ALRT", "value": 1}},
    {"property": {"name": "HIGH_HR_ALRT", "value": 0}},
    {"property": {"name": "SOCK_DISCON_ALRT", "value": 0}},
    {"property": {"name": "SOCK_OFF", "value": 0}},
    {"property": {"name": "LOW_BATT_ALRT", "value": 0}},
    {"property": {"name": "LOST_POWER_ALRT", "value": 0}},
]

FIREBASE_SIGNIN = {
    "kind": "identitytoolkit#VerifyPasswordResponse",
    "localId": "uid-123456",
    "email": "test@example.com",
    "idToken": "firebase-id-token-1",
    "refreshToken": "firebase-refresh-token-1",
    "expiresIn": "3600",
}

FIREBASE_REFRESH = {
    "access_token": "firebase-id-token-1",
    "expires_in": "3600",
    "token_type": "Bearer",
    "refresh_token": "firebase-refresh-token-1",
    "user_id": "uid-123456",
    "id_token": "firebase-id-token-2",
}

AYLA_TOKEN = {
    "access_token": "ayla-access-token-1",
    "expires_in": "3600",
    "refresh_token": "ayla-refresh-token-1",
    "role": "EndUser",
    "role_tags": [],
    "url": "https://user-field-1a2039d9.aylanetworks.com",
}
