"""Constants for the Xtherma integration."""

DOMAIN = "xtherma_fp"

# current version of the config entry (single source; used by the config
# flow class body and async_migrate_entry); version 2 stamps
# rest_api_version on REST entries
VERSION = 2
MINOR_VERSION = 0

MANUFACTURER = "Xtherma"

# configuration keys.
# CONF_API_KEY is already defined by homeassistant.const
CONF_CONNECTION = "connection"
CONF_SERIAL_NUMBER = "serial_number"

# connection variants
CONF_CONNECTION_RESTAPI = "rest_api"
CONF_CONNECTION_MODBUSTCP = "modbus_tcp"

# options keys
CONF_DETECT_EMPTY_MODBUS_DATA = "detect_empty_modbus_data"

FERNPORTAL_URL = "https://fernportal.xtherma.de/api/device"
FERNPORTAL_URL_V2 = "https://fernportal.xtherma.de/api/v2"

# stored REST API version of a config entry (v2 is a stored property,
# never runtime sniffing)
CONF_REST_API_VERSION = "rest_api_version"
REST_API_VERSION_1 = 1
REST_API_VERSION_2 = 2

# client-side pre-validation pattern for Xtherma Fernportal API v2 keys;
# keeps typos from costing portal quota
API_KEY_PATTERN = r"^xth_[a-z0-9]{12}_.+$"

# poll interval per entry: 61 s. Comfortably inside both REST quotas
# (v1: 1500 requests/day + spacing; v2: 50 requests/min per account, so
# ~15 v2 entries per account are comfortable)
FERNPORTAL_RATE_LIMIT_S = 61

# timeout in seconds before we stop trying to get a response
FERNPORTAL_TIMEOUT_S = 10

# keys in the response data

# element on top level
KEY_TELEMETRY = "telemetry"
KEY_SETTINGS = "settings"

# data entry keys in data and db_data
KEY_ENTRY_KEY = "key"
KEY_ENTRY_VALUE = "value"
KEY_ENTRY_INPUT_FACTOR = "input_factor"
KEY_ENTRY_OUTPUT_FACTOR = "output_factor"

# keys in the Xtherma Fernportal API v2 /values response; all values are
# fetched, so unknown_keys stays empty and no keys= filter is sent
KEY_ITEMS = "items"
KEY_UNIT = "unit"
KEY_PENDING = "pending"
KEY_OBSERVED_AT = "observed_at"
KEY_UNKNOWN_KEYS = "unknown_keys"
KEY_AVAILABILITY = "availability"

# keys in the REST API v2 error envelope and cursor pagination
KEY_ERROR = "error"
KEY_ERROR_CODE = "code"
KEY_NEXT_CURSOR = "next_cursor"
KEY_CURSOR = "cursor"

# keys in the Xtherma Fernportal API v2 /me + /devices responses (config flow)
KEY_CREDENTIAL = "credential"
KEY_SCOPES = "scopes"
KEY_DEVICE_RESTRICTION = "device_restriction"
KEY_STATUS = "status"
KEY_STATUS_GRACE = "grace"
KEY_EXPIRES_AT = "expires_at"
KEY_DEVICE_TYPE = "device_type"
KEY_IS_ONLINE = "is_online"
KEY_BLOCKED = "blocked"

# additional entity state attributes
EXTRA_STATE_ATTRIBUTE_PARAMETER = "parameter"
