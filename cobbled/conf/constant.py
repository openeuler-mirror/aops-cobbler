#!/usr/bin/python3
# ******************************************************************************
# Copyright (c) iSoftStone Technologies Co., Ltd. 2023-2024. All rights reserved.
# licensed under the Mulan PSL v2.
# You can use this software according to the terms and conditions of the Mulan PSL v2.
# You may obtain a copy of Mulan PSL v2 at:
#     http://license.coscl.org.cn/MulanPSL2
# THIS SOFTWARE IS PROVIDED ON AN 'AS IS' BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FIT FOR A PARTICULAR
# PURPOSE.
# See the Mulan PSL v2 for more details.
# ******************************************************************************/
"""
Time:
Author:
Description: manager constant
"""


class ConfigCons:
    import os

    BASE_CONFIG_PATH = "/etc/aops/"

    # path of manager configuration
    MANAGER_CONFIG_PATH = os.path.join(BASE_CONFIG_PATH, 'aops-cobbler.ini')


class PowerCons:
    VALID_MODES = ("off", "query", "control")
    VALID_ACTIONS = ("power_on", "power_soft", "power_off", "power_reset")
    MAX_BATCH_SIZE = 10
    SINGLE_CALL_TIMEOUT = 5.0
    BATCH_BUDGET_SECONDS = 30.0
    MIN_WRITE_BUDGET_SECONDS = 5.0
    MAX_CONCURRENCY = 2
    CANCEL_IPMI_TIMEOUT = 15


class RouteCons:
    QUERY_POWER_STATUS = "/cobbler/queryPowerStatus"
    CONTROL_POWER = "/cobbler/controlPower"

    # cobbler route
    UPLOAD_ISO = "/cobbler/uploadISO"
    QUERY_ISO = "/cobbler/queryISO"
    DELETE_ISO = "/cobbler/deleteISO"

    ADD_KICKSTART = "/cobbler/addKickstart"
    QUERY_KICKSTART = "/cobbler/queryKickstart"
    UPDATE_KICKSTART = "/cobbler/updateKickstart"
    DELETE_KICKSTART = "/cobbler/deleteKickstart"

    PRECHECK_INSTALL = "/cobbler/precheckInstall"
    AUTO_INSTALL = "/cobbler/autoInstall"
    CANCEL_INSTALL = "/cobbler/cancelInstall"
    NOTIFY = "/cobbler/notify"
    QUERY_INSTALL_PROGRESS = "/cobbler/queryInstallProgress"
    QUERY_INSTALL_LOG = "/cobbler/queryInstallLog"
    DOWNLOAD_LOG_FILE = "/cobbler/downloadLogFile"

    ADD_HOST = "/cobbler/addHost"
    BATCH_ADD_HOST = "/cobbler/batchAddHost"
    UPDATE_HOST = "/cobbler/updateHost"
    DELETE_HOST = "/cobbler/deleteHost"
    QUERY_HOSTS = "/cobbler/queryHosts"
    GET_HOST_TEMPLATE_FILE = "/cobbler/getHostTemplateFile"

    UPLOAD_SCRIPT = "/cobbler/uploadScript"
    QUERY_SCRIPT = "/cobbler/queryScript"
    DELETE_SCRIPT = "/cobbler/deleteScript"

    HEALTH = "/cobbler/health"


class HostCons:
    # host template file content
    HOST_TEMPLATE_FILE_CONTENT = """host_name,host_mac,bmc_ip,bmc_user_name,bmc_passwd
    test-host1,18:56:44:21:db:ef,10.10.10.1,admin,123456
    test-host2,18:56:44:21:db:ed,10.10.10.2,admin,123456
    """

    ADD_HOST_FAILED_TIPS = "The host add failed."
    ADD_HOST_SUCCESS_TIPS = "The host add successfully."

    BATCH_ADD_HOST_FAILED_TIPS = "Batch add hosts failed."
    BATCH_ADD_HOST_SUCCESS_TIPS = "Batch add hosts successfully."

    UPDATE_HOST_FAILED_TIPS = "The host update failed."
    UPDATE_HOST_SUCCESS_TIPS = "The host update successfully."

    DELETE_HOST_FAILED_TIPS = "The host delete failed."
    DELETE_HOST_SUCCESS_TIPS = "The host delete successfully."

    QUERY_HOST_FAILED_TIPS = "Query host failed."
    QUERY_HOST_SUCCESS_TIPS = "Query host successfully."

    BMC_IP_DUPLICATED_TIPS = "The bmc ip is duplicated."
    HOST_MAC_DUPLICATED_TIPS = "The host mac is duplicated."
    HOST_ID_DUPLICATED_TIPS = "The host_id is duplicated."

    CHECK_HOST_EXITS_TIPS = "The host not exists."
    CHECK_HOST_NAME_TIPS = "The host_name can not be none and must comply with hostname rules."
    CHECK_HOST_MAC_TIPS = "The host_mac can not be none and must comply with mac rules."
    CHECK_HOST_ID_TIPS = "The host_id can not be none and must be a valid UUID string."
    CHECK_HOST_IP_TIPS = "The host ip must comply with IP rules."
    CHECK_HOST_LIST_TIPS = "The host list can not be none and length must be less than 100."
    CHECK_BMC_IP_TIPS = "The bmc ip can not be none and must comply with IP rules."
    CHECK_BMC_USER_NAME_TIPS = "The bmc user name can not be none and length must be less than 128."
    CHECK_BMC_PASSWD_TIPS = "The bmc passwd can not be none and length must be less than 128."
    CHECK_HOST_STATUS_TIPS = "The host status must be 0,1,2,3 or 4"
    CHECK_BMC_CONNECTION_TIPS = "Check bmc connection failed."
    CHECK_BMC_PASSWD_DECRYPT_TIPS = "The stored BMC password cannot be decrypted; the AES key may have changed."
    CHECK_PAGE_NO_TIPS = "The page_no must be an integer greater than 0."
    CHECK_PAGE_SIZE_TIPS = "The page_size must be an integer greater than 0 and less than 100."
    QUERY_CLEANUP_STATES = ("none", "pending", "done")
    MAX_QUERY_KEYWORD_LENGTH = 128
    MAX_QUERY_FILTER_LIST_LENGTH = 100
    CHECK_CLEANUP_STATE_TIPS = "The cleanup_state must be none, pending or done."
    CHECK_QUERY_FILTER_STR_TIPS = "The query filter value must be a string."
    CHECK_KEYWORD_TIPS = "The keyword must be a string with length less than or equal to 128."


class ISOCons:
    CHECK_ISO_NAME_TIPS = "The iso name can not be none and must be [A-Za-z0-9_-] and must not include arch and " \
                          "length less than 128. "
    CHECK_ISO_ARCH_TIPS = "The iso arch can not be none and must be x86_64 or aarch64."
    CHECK_ISO_SUFFIX_TIPS = "The iso file suffix must be .iso."
    CHECK_ISO_EXITS_TIPS = "The iso file already exists in remote cobbler server."
    MOUNT_ISO_FAILED_TIPS = "Failed to mount the iso file."
    IMPORT_ISO_FAILED_TIPS = "Failed to import the iso file into Cobbler."
    DELETE_ISO_FAILED_TIPS = "Failed to delete the iso file from Cobbler."
    QUERY_ISO_FAILED_TIPS = "Failed to query the iso files from Cobbler."

    UPLOAD_ISO_SUCCESS_TIPS = "The iso background import in progress, please refresh the query list later."
    DELETE_ISO_SUCCESS_TIPS = "The iso delete successfully."


class KsCons:
    CHECK_KS_NAME_TIPS = "The ks name can not be none and must be [A-Za-z0-9_-] and length less than 128."
    CHECK_KS_CONTENT_TIPS = "The ks content can not be none"
    CHECK_KS_EXITS_TIPS = "The kickstart file not exist."
    CHECK_KS_VALIDATOR_MISSING_TIPS = "ksvalidator is not installed or not on PATH."
    CHECK_KS_VALIDATOR_TIMEOUT_TIPS = "ksvalidator validation timed out."
    CHECK_KS_VALIDATOR_RUN_TIPS = "Failed to run ksvalidator."

    ADD_KS_SUCCESS_TIPS = "The kickstart add successfully."
    UPDATE_KS_SUCCESS_TIPS = "The kickstart update successfully."
    DELETE_KS_SUCCESS_TIPS = "The kickstart delete successfully."


class InstallCons:
    PRECHECK_MAX_CONCURRENCY = 2
    PRECHECK_BMC_WORKERS = 5
    PRECHECK_BATCH_BUDGET_SECONDS = 30.0
    PRECHECK_BMC_SINGLE_TIMEOUT = 5.0
    PRECHECK_COBBLER_TIMEOUT = 10.0
    PRECHECK_RPM_BUDGET_SECONDS = 15.0
    PRECHECK_BUSY_TIPS = "并发预检已达上限，请稍后重试"
    PRECHECK_DATABASE_ERROR_TIPS = "查询预检主机信息失败"
    PRECHECK_BMC_FAILED_TIPS = "BMC 连通性探测失败或凭据无效"
    PRECHECK_DEADLINE_TIPS = "预检剩余时间不足，已跳过探测"
    PRECHECK_SUCCESS_TIPS = "预检完成"

    CHECK_LOG_FILE_EXITS_TIPS = "The os install log file not exists."
    CHECK_LOG_FILE_NAME_TIPS = "The log file name can not be none."
    CHECK_RPM_EXITS_TIPS = "The rpm not exists: "
    CHECK_RPM_NAME_TIPS = "Invalid install_rpm package names."
    CHECK_RPM_SEARCH_TIPS = "Failed to check rpm package: "
    CHECK_RPM_TIMEOUT_TIPS = "RPM package search timed out: "
    CHECK_RPM_RUN_TIPS = "Failed to run RPM package search: "
    CHECK_ISO_EXITS_TIPS = "The iso file not exists in remote cobbler server."
    WRITE_AUTOINSTALL_KS_TIPS = "Write autoinstall ks template to cobbler server error."
    SET_ENABLE_PXE_TIPS = "Modify cobbler server profile to set enable pxe menu error."
    COBBLER_SYNC_TIPS = "Cobbler sync error."
    IPMI_COMMAND_EXECUTE_TIPS = "execute ipmi command to chassis bootdev pxe failed or power reset failed"
    COBBLER_SYSTEM_TIPS = "cobbler remote server save system or sync dhcp failed"

    AUTO_INSTALL_SUCCESS_TIPS = "The os installation command have been successfully announced."
    CANCEL_INSTALL_SUCCESS_TIPS = "The os installation cancel command has been processed."
    CANCEL_INSTALL_FAILED_TIPS = "The os installation cancel failed."
    AUTO_INSTALL_NOTIFY_TIPS = "Notify aops-cobbler to update host info successfully."
    CANCEL_POWER_ACTIONS = ("none", "boot_disk", "power_off")
    CHECK_POWER_ACTION_TIPS = "The power_action must be one of none, boot_disk, power_off."
    CHECK_CANCEL_HOST_IDENTIFIER_TIPS = "Each host must provide at least one of host_id or bmc_ip."
    CHECK_INSTALLATION_ROUND_TIPS = "The installation_round must be a valid lowercase UUID string."
    CANCEL_HOST_IDENTIFIER_MISMATCH_TIPS = "The host_id and bmc_ip do not refer to the same host."
    CANCEL_HOST_NOT_INSTALLING_TIPS = "The host is not currently installing."
    CANCEL_LEGACY_ROUND_MISSING_TIPS = "Legacy installation without installation_round requires manual cleanup."
    CANCEL_IPMI_BOOT_DISK_FAILED_TIPS = "Failed to set boot device to disk via IPMI."
    CANCEL_IPMI_POWER_OFF_FAILED_TIPS = "Failed to set boot device to disk or power off via IPMI."
    MODIFY_PXE_LINUX_DEFAULT_TIPS = "Modify pxe linux default file to add inst error."
    NO_AVAILABLE_IP_LEFT_TIPS = "There are no available IP resources left"
    CHECK_REUSE_HOST_IP_TIPS = "The reuse_host_ip must be a boolean."
    HOST_IP_DUPLICATED_IN_REQUEST_TIPS = "The host_ip is duplicated in host_list."
    HOST_IP_OCCUPIED_TIPS = "The host_ip is already occupied by another host."
    HOST_IP_OUT_OF_SUBNET_TIPS = "The host_ip is outside the usable provisioning subnet."
    HOST_IP_CONFLICTS_GATEWAY_TIPS = "The host_ip conflicts with the provisioning gateway."
    HOST_IP_CONFLICTS_SERVER_TIPS = "The host_ip conflicts with the provisioning server IP."

    PXE_CONFIG_DIR = "/var/lib/tftpboot/pxelinux.cfg"
    INSTALL_LOG_FORWARD_CMD = "\nlogging --host=ip_addr\n"


class ScriptCons:
    CHECK_SCRIPT_NAME_TIPS = "The script name can not be none and must be [A-Za-z0-9_-] and length less than 128."
    CHECK_SCRIPT_SUFFIX_TIPS = "The script file suffix must be .sh."
    CHECK_SCRIPT_SIZE_TIPS = "The script file is too large and must be less than "
    CHECK_SCRIPT_EXITS_TIPS = "The script file not exist."
    CHECK_SCRIPT_FILE_TIPS = "The script file can not be none."
    CHECK_SCRIPT_SYNTAX_TOOL_MISSING_TIPS = "bash is not installed or not on PATH."
    CHECK_SCRIPT_SYNTAX_TOOL_RUN_TIPS = "Failed to run bash syntax check."
    UPLOAD_SCRIPT_SUCCESS_TIPS = "The script file upload successfully."
    DELETE_SCRIPT_SUCCESS_TIPS = "The script file delete successfully."


class HealthCons:
    COBBLER_TIMEOUT = 3
    MYSQL_TIMEOUT = 3
    CACHE_TTL_SECONDS = 5.0
    WAIT_TIMEOUT_SECONDS = 10.0
    SCHEDULER_JOB_ID = "1000"
    REQUIRED_TABLES = ("raw_host", "installation_cleanup")
    VALID_MODES = ("full", "live")

    HEALTHY_TIPS = "Service is healthy."
    DEGRADED_TIPS = "Service is degraded."
    UNHEALTHY_TIPS = "Service is unhealthy."
    INVALID_MODE_TIPS = "Invalid health check mode. Supported values: full, live."
    INVALID_REFRESH_TIPS = "Invalid refresh parameter. Supported values: 0, 1, true, false."
