"""GTK4/libadwaita application shell: sidebar navigation, page lifecycle and shared styles."""
from __future__ import annotations
import os
import sys
import threading
from datetime import datetime
from pathlib import Path
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango
from px_center import STAGE, __version__
from px_center.dashboard_view import DashboardView
from px_center.navigation import NavigationState
from px_center.performance_view import PerformanceView
from px_center.startup_view import StartupView
from px_center.storage_view import StorageView
from px_center.updates_view import UpdatesView
from px_center.services_view import ServicesView
from px_center.hardware_view import HardwareView
from px_center.network_view import NetworkView
from px_center.diagnostics_view import DiagnosticsView
from px_center.startup_apps_view import StartupAppsView
from px_center.software_view import SoftwareView
from px_center.settings_view import SettingsView
from px_center.disk_health_view import DiskHealthView
from px_center.sensors_view import SensorsView
from px_center.maintenance_view import MaintenanceView
from px_center.security_view import SecurityView
from px_center.drivers_view import DriversView
from px_center.backup_view import BackupView
from px_center.notifications import URGENT_CATEGORIES, NotificationCenter, enabled_categories, in_quiet_hours
from px_center.external_drives import connected_condition, external_drives, is_external
from px_center.text import plural
from px_center.notifications_view import NotificationsView
from px_center.dashboard_insights import conditions_from
from px_center.usage_tracker import notify
from px_center.task_panel import CHANGES
from px_center.design_system import LabeledButton
from px_center.dashboard_customize import CustomizeDialog
from px_center.settings import load_settings, update_settings

from px_center.problem_report import install_error_log
APP_ID = "io.github.pixilsoftware.PXCenter"
STARTUP_CHECK_DELAY = 3  # seconds after the window opens
# Shorter sidebar labels where the full page title would be truncated.
SIDEBAR_TITLES = {"software": "Installed Software", "network": "Network", "hardware": "Hardware & Battery"}
# Each page's icon, from Phosphor (MIT, px_center/icons): drawn as an outline, filled on hover and for the open page.
NAVIGATION_GROUPS = (
    ("Overview", (("dashboard", "ph-squares-four"), ("notifications", "ph-bell"), ("performance", "ph-gauge"))),
    ("System", (("hardware", "ph-laptop"), ("drivers", "ph-circuitry"), ("sensors", "ph-thermometer"), ("storage", "ph-hard-drives"),
                ("disk_health", "ph-heartbeat"), ("network", "ph-wifi-high"), ("security", "ph-shield-check"), ("backup", "ph-floppy-disk"))),
    ("Software", (("updates", "ph-arrow-circle-down"), ("maintenance", "ph-wrench"), ("software", "ph-package"), ("startup_apps", "ph-rocket-launch"))),
    ("Diagnostics", (("services", "ph-gear-six"), ("startup", "ph-timer"), ("diagnostics", "ph-stethoscope"))),
    ("App", (("settings", "ph-sliders-horizontal"),)),
)
CSS = b"""window { background: @window_bg_color; }flowbox > flowboxchild { background: none; }.live-tile { background: alpha(@card_bg_color, .94); border: 1px solid alpha(@borders, .62); border-radius: 16px; padding: 14px 16px; }.live-tile-icon { color: @accent_color; }.live-tile-value { font-size: 22px; font-weight: 800; }.health-good { color: @success_color; }.health-caution { color: @warning_color; }.health-bad { color: @error_color; }.health-unknown { color: alpha(@window_fg_color, .6); }.health-tile { background: alpha(@card_bg_color, .94); border: 1px solid alpha(@borders, .62); border-radius: 16px; padding: 12px 14px; }.health-tile-status { font-weight: 800; }flowboxchild:selected .health-tile { border-color: @accent_color; background: alpha(@accent_bg_color, .12); }.attention-row image { color: @warning_color; }.system-line { font-size: 13px; }.update-line { padding: 10px 14px; }.update-line-name { font-weight: 700; }.update-version-new { font-size: 13px; font-weight: 700; font-feature-settings: "tnum"; }.update-size { font-weight: 800; font-feature-settings: "tnum"; }.update-icon-well { -gtk-icon-size: 18px; min-width: 32px; min-height: 32px; border-radius: 9px; background: alpha(@window_fg_color, .07); color: alpha(@window_fg_color, .75); }.update-badge { font-size: 11px; font-weight: 700; padding: 1px 8px; border-radius: 999px; }.badge-security { background: alpha(@error_color, .16); color: @error_color; }.badge-bugfix { background: alpha(@accent_bg_color, .18); color: @accent_color; }.badge-enhancement { background: alpha(@success_color, .16); color: @success_color; }.badge-newpackage { background: alpha(@window_fg_color, .10); }.badge-restart { background: alpha(@warning_color, .18); color: @warning_color; }.update-line-version { font-size: 13px; color: alpha(@window_fg_color, .7); font-feature-settings: "tnum"; }.location-size { font-size: 15px; font-weight: 800; font-feature-settings: "tnum"; }.storage-line { padding: 8px 12px; border-radius: 10px; background: alpha(@window_fg_color, .04); }.storage-line-name { font-weight: 700; }.device-row { padding: 6px 4px; }.device-spark { border: 1px solid alpha(@accent_bg_color, .55); border-radius: 6px; padding: 2px; background: alpha(@accent_bg_color, .06); }.device-title { font-weight: 700; }.device-list { border-right: 1px solid alpha(@borders, .5); padding-right: 8px; }.fact-value { font-weight: 700; font-feature-settings: "tnum"; }.table-section { font-weight: 800; }.row-status { font-size: 12px; font-weight: 700; color: @warning_color; }.side-panel { padding: 16px; }.control-blocked { padding: 10px 12px; border-radius: 10px; background: alpha(@window_fg_color, .06); }.control-limits { padding-top: 6px; border-top: 1px solid alpha(@borders, .5); }.hero-value { font-size: 40px; font-weight: 800; letter-spacing: -0.5px; }.insight-card { background: alpha(@card_bg_color, .94); border: 1px solid alpha(@borders, .62); border-radius: 16px; padding: 16px 18px; }.insight-title { font-size: 15px; font-weight: 700; }.insight-meta, .legend-label { font-size: 12px; color: alpha(@window_fg_color, .62); }.insight-caption { font-size: 13px; color: alpha(@window_fg_color, .78); }.meter-name { font-size: 13px; }.meter-figure { font-size: 13px; font-weight: 700; font-feature-settings: "tnum"; }.sidebar-group-heading { font-size: 12px; font-weight: 700; color: alpha(@window_fg_color, .6); margin: 14px 12px 4px 12px; }.dashboard-title { font-size: 32px; font-weight: 800; letter-spacing: -0.6px; }.dashboard-subtitle { color: alpha(@window_fg_color, .68); font-size: 15px; line-height: 1.35; }.glass-card, .performance-summary { background: alpha(@card_bg_color, .94); border: 1px solid alpha(@borders, .62); border-radius: 20px; padding: 20px; box-shadow: 0 6px 20px alpha(#000, .14); }.status-strip { background: alpha(@accent_bg_color, .055); border: 1px solid alpha(@accent_bg_color, .16); border-radius: 16px; padding: 10px 14px; }.metric-icon { background: alpha(@accent_bg_color, .19); color: @accent_color; border-radius: 999px; padding: 10px; }.metric-label { color: alpha(@window_fg_color, .66); font-weight: 700; font-size: 12px; }.metric-detail, .summary-detail { color: alpha(@window_fg_color, .68); font-size: 12px; line-height: 1.35; }.summary-title { font-weight: 800; font-size: 16px; }.unavailable { color: @warning_color; }.performance-table { border: 1px solid alpha(@borders, .58); border-radius: 16px; }.live-indicator { color: @success_color; font-weight: 700; }.meter-panel { background: alpha(@window_fg_color, .035); border-radius: 16px; padding: 12px; }.technical-details { margin-top: 8px; color: alpha(@window_fg_color, .76); }.section-heading { font-size: 20px; font-weight: 800; letter-spacing: -0.25px; }.thermal-reading .metric-icon { padding: 7px; }.thermal-reading { background: alpha(@window_fg_color, .035); border: 1px solid alpha(@borders, .38); border-radius: 14px; padding: 10px 12px; }.thermal-value { font-size: 20px; font-weight: 800; letter-spacing: -0.25px; }.thermal-copy { min-width: 0; }.hardware-mini-card { background: alpha(@window_fg_color, .035); border: 1px solid alpha(@borders, .38); border-radius: 16px; padding: 14px; }.metric-summary { background: alpha(@card_bg_color, .82); border: 1px solid alpha(@borders, .48); border-radius: 18px; padding: 14px 16px; box-shadow: 0 3px 12px alpha(#000, .08); }.metric-summary-value { font-size: 20px; font-weight: 800; letter-spacing: -0.3px; }.table-process-name { font-weight: 650; }.numeric-cell { font-feature-settings: "tnum"; font-weight: 650; }.performance-table row:selected { background: alpha(@accent_bg_color, .16); }.performance-table columnheader { color: alpha(@window_fg_color, .78); font-weight: 750; }.network-interface-card { background: alpha(@window_fg_color, .035); border: 1px solid alpha(@borders, .42); border-radius: 16px; padding: 14px; }.network-page { background-image: linear-gradient(to bottom right, alpha(@accent_bg_color, .035), alpha(@window_bg_color, 0) 42%); }.network-header-grid { padding: 0; }.network-header-grid > flowboxchild { padding: 0; background: none; }.network-live-header { background-image: linear-gradient(to bottom right, alpha(@card_bg_color, .96), alpha(@window_fg_color, .045)); border: 1px solid alpha(@accent_bg_color, .24); border-radius: 20px; padding: 13px 15px; box-shadow: 0 6px 18px alpha(#000, .12); }.network-live-title { color: @accent_color; font-weight: 800; }.network-icon-well, .network-card-icon { background: alpha(@accent_bg_color, .16); color: @accent_color; border: 1px solid alpha(@accent_bg_color, .24); border-radius: 14px; padding: 10px; }.network-view-switcher { margin: 0 0 2px; padding: 3px; background: alpha(@window_fg_color, .035); border: 1px solid alpha(@borders, .34); border-radius: 13px; }.network-view-switcher button { min-width: 44px; }.network-dashboard-card, .network-wide-panel { background-image: linear-gradient(to bottom right, alpha(@card_bg_color, .97), alpha(@window_fg_color, .04)); border: 1px solid alpha(@borders, .56); border-radius: 20px; padding: 17px; box-shadow: 0 6px 19px alpha(#000, .13); }.network-budget-hero { background-image: linear-gradient(135deg, alpha(@accent_bg_color, .18), alpha(@card_bg_color, .97) 62%); border: 1px solid alpha(@accent_bg_color, .40); border-radius: 22px; padding: 19px 20px; box-shadow: 0 8px 24px alpha(#000, .16); }.network-budget-kicker { color: alpha(@window_fg_color, .66); font-size: 11px; font-weight: 800; letter-spacing: .7px; }.network-budget-hero .network-card-value { font-size: 34px; letter-spacing: -0.8px; }.network-budget-disclaimer { color: alpha(@window_fg_color, .62); font-size: 11px; }.network-budget-stat-label { color: alpha(@window_fg_color, .60); font-size: 11px; font-weight: 700; }.network-budget-stat-value { font-size: 18px; font-weight: 800; font-feature-settings: "tnum"; }.network-connected-card { background-image: linear-gradient(to bottom right, alpha(@card_bg_color, .98), alpha(@accent_bg_color, .055)); padding: 14px 16px; }.network-live-inline { border-top: 1px solid alpha(@borders, .34); margin-top: 3px; padding-top: 11px; }.network-tracker-controls > flowboxchild { padding: 0; background: none; }.network-tracker-controls button { min-height: 30px; padding: 5px 12px; }.network-card-title { font-size: 15px; font-weight: 800; }.network-card-value { font-size: 24px; font-weight: 850; letter-spacing: -0.45px; font-feature-settings: "tnum"; }.network-panel-value { font-size: 17px; font-weight: 800; font-feature-settings: "tnum"; }.network-transfer-breakdown { font-feature-settings: "tnum"; font-weight: 650; }.network-card-note { color: alpha(@window_fg_color, .68); }.network-progress trough { min-height: 10px; border-radius: 999px; background: alpha(@window_fg_color, .12); }.network-progress progress { border-radius: 999px; background-image: linear-gradient(to right, alpha(@accent_color, .82), @accent_color); }.network-usage-summary { background: alpha(@card_bg_color, .90); border: 1px solid alpha(@borders, .50); border-radius: 20px; padding: 14px; box-shadow: 0 4px 14px alpha(#000, .10); }.network-usage-cell { background: alpha(@window_fg_color, .032); border: 1px solid alpha(@borders, .32); border-radius: 15px; padding: 11px 12px; }.network-usage-icon { color: @accent_color; background: alpha(@accent_bg_color, .13); border-radius: 9px; padding: 6px; }.network-usage-title, .network-rate-label { color: alpha(@window_fg_color, .72); font-size: 12px; font-weight: 800; }.network-usage-value { font-size: 22px; font-weight: 850; letter-spacing: -.35px; font-feature-settings: "tnum"; }.network-rate-value { font-size: 23px; font-weight: 850; letter-spacing: -.4px; font-feature-settings: "tnum"; }.network-budget-editor { background-image: linear-gradient(to bottom right, alpha(@accent_bg_color, .085), alpha(@card_bg_color, .90)); border: 1px solid alpha(@accent_bg_color, .30); border-radius: 18px; padding: 16px; box-shadow: 0 5px 16px alpha(#000, .10); }.network-budget-group { background: alpha(@window_fg_color, .03); border: 1px solid alpha(@borders, .34); border-radius: 14px; padding: 11px 12px; }.network-history-summary { background: alpha(@accent_bg_color, .09); border: 1px solid alpha(@accent_bg_color, .24); border-radius: 16px; padding: 12px 14px; }.network-history-list { background: alpha(@window_fg_color, .018); border: 1px solid alpha(@borders, .34); border-radius: 18px; padding: 8px; }.network-session-row { background: alpha(@card_bg_color, .76); border: 1px solid alpha(@borders, .34); border-radius: 13px; padding: 8px 11px; }.network-session-title { font-weight: 750; font-feature-settings: "tnum"; }.network-session-state { color: @accent_color; font-weight: 750; }.network-session-partial { color: @warning_color; }.network-session-ongoing { color: @success_color; }.network-session-stat-label { color: alpha(@window_fg_color, .58); font-size: 11px; font-weight: 700; }.network-session-stat { font-feature-settings: "tnum"; font-weight: 750; }.network-session-total .network-session-stat { color: @accent_color; font-weight: 850; }.network-connection-strip { background-image: linear-gradient(to bottom right, alpha(@card_bg_color, .97), alpha(@accent_bg_color, .045)); border: 1px solid alpha(@borders, .54); border-radius: 20px; padding: 15px; box-shadow: 0 5px 17px alpha(#000, .11); }.network-connection-content { padding: 0; }.network-connection-metric { background: alpha(@window_fg_color, .028); border: 1px solid alpha(@borders, .28); padding: 12px 14px; }.network-interface-list { background: alpha(@window_fg_color, .018); border: 1px solid alpha(@borders, .34); border-radius: 18px; padding: 8px; }.network-interface-panel, .network-config-panel { margin: 0; }.network-config-panel { background-image: linear-gradient(to bottom right, alpha(@card_bg_color, .96), alpha(@window_fg_color, .035)); border: 1px solid alpha(@borders, .50); border-radius: 18px; padding: 14px; box-shadow: 0 4px 14px alpha(#000, .10); }.network-interface-card { border-radius: 13px; padding: 10px 12px; }.network-interface-state { color: alpha(@window_fg_color, .70); font-size: 12px; }.network-interface-rate { font-feature-settings: "tnum"; font-weight: 750; }.network-interface-title { font-weight: 800; font-size: 15px; }.selection-summary { background: alpha(@accent_bg_color, .10); border: 1px solid alpha(@accent_bg_color, .28); border-radius: 14px; padding: 10px 12px; }.primary-interface { border-color: alpha(@accent_bg_color, .45); }button.suggested-action { border-radius: 999px; font-weight: 700; }.updates-check-method, .service-section { background: alpha(@card_bg_color, .94); border: 1px solid alpha(@borders, .62); border-radius: 20px; padding: 18px; box-shadow: 0 5px 16px alpha(#000, .11); }.service-row { background: alpha(@window_fg_color, .035); border: 1px solid alpha(@borders, .40); border-radius: 14px; padding: 11px 13px 11px 8px; }.service-row { min-height: 34px; }.updates-check-method { min-width: 250px; }.updates-check-method button { margin-top: 4px; }.service-row-name { font-weight: 750; }.service-state { font-feature-settings: "tnum"; color: alpha(@window_fg_color, .72); }.service-state-icon { color: alpha(@window_fg_color, .72); }.service-section-heading { font-size: 18px; font-weight: 800; }.service-summary-note { color: alpha(@window_fg_color, .68); font-size: 12px; line-height: 1.35; }.startup-technical-output { background: alpha(@window_fg_color, .035); border: 1px solid alpha(@borders, .42); border-radius: 12px; padding: 10px; font-family: monospace; font-size: 12px; }.filter-group { background: alpha(@window_fg_color, .035); border: 1px solid alpha(@borders, .42); border-radius: 14px; padding: 10px 12px; }.filter-group-title { color: alpha(@window_fg_color, .66); font-size: 12px; font-weight: 700; }.diagnostic-event, .startup-app-row { background: alpha(@window_fg_color, .035); border: 1px solid alpha(@borders, .42); border-radius: 15px; padding: 11px 13px; }.diagnostic-event-details { border-top: 1px solid alpha(@borders, .42); margin-top: 4px; padding-top: 10px; }.diagnostic-event-title, .startup-app-name { font-weight: 750; }.diagnostic-severity-error { color: @error_color; }.diagnostic-severity-warning { color: @warning_color; }.diagnostic-severity-neutral { color: alpha(@window_fg_color, .72); }.startup-app-state { font-size: 12px; font-weight: 750; }.startup-app-configured { color: @success_color; }.startup-app-disabled { color: alpha(@window_fg_color, .68); }.software-summary-card { min-width: 172px; }.software-details-header { min-width: 0; }button:focus-visible, entry:focus-visible, searchentry:focus-visible, dropdown:focus-visible { outline: 2px solid alpha(@accent_color, .85); outline-offset: 2px; }
window { background-image: linear-gradient(165deg, alpha(@accent_bg_color, .075), alpha(@window_bg_color, 0) 40%); }.insight-card, .live-tile, .glass-card, .performance-summary, .updates-check-method, .service-section, .metric-summary, .row-list, .network-dashboard-card, .network-wide-panel, .network-usage-summary, .network-connection-strip, .network-config-panel, .network-budget-editor, .network-connected-card, .network-history-summary { background-color: @card_bg_color; background-image: linear-gradient(to bottom, alpha(@window_fg_color, .04), alpha(@window_fg_color, 0) 60%); border: 1px solid alpha(@borders, .55); border-radius: 18px; padding: 18px 20px; box-shadow: inset 0 1px 0 alpha(white, .07), 0 1px 2px alpha(black, .10), 0 10px 26px alpha(black, .13); }.live-tile { padding: 15px 17px; }.row-list { padding: 0; }.hero-card, .network-budget-hero { background-color: @card_bg_color; background-image: linear-gradient(135deg, alpha(@accent_bg_color, .22), alpha(@accent_bg_color, 0) 58%); border: 1px solid alpha(@accent_bg_color, .36); border-radius: 18px; padding: 20px 22px; box-shadow: inset 0 1px 0 alpha(white, .09), 0 1px 2px alpha(black, .10), 0 12px 30px alpha(black, .16); }.network-page { background-image: none; }.network-live-header { background: none; border: none; padding: 0; box-shadow: none; }.meter-panel, .hardware-mini-card, .thermal-reading, .network-usage-cell, .network-budget-group, .network-connection-metric, .network-interface-card, .network-session-row, .filter-group { background-image: none; background-color: alpha(@window_fg_color, .045); border: 1px solid alpha(@borders, .34); border-radius: 14px; box-shadow: inset 0 1px 0 alpha(white, .04); }.glass-card .hardware-mini-card, .glass-card .meter-panel { background: none; border: none; padding: 0; box-shadow: none; }.network-history-list, .network-interface-list { background: none; border: none; padding: 0; }.metric-icon, .network-icon-well, .network-card-icon, .network-usage-icon, .live-tile-icon { background-color: transparent; background-image: linear-gradient(to bottom, alpha(@accent_bg_color, .34), alpha(@accent_bg_color, .16)); color: @accent_color; border: none; border-radius: 11px; padding: 8px; box-shadow: inset 0 1px 0 alpha(white, .12); }.live-tile-icon { padding: 7px; }.tile-memory .live-tile-icon { background-image: linear-gradient(to bottom, alpha(@orange_3, .36), alpha(@orange_3, .16)); color: @orange_3; }.tile-storage .live-tile-icon { background-image: linear-gradient(to bottom, alpha(@green_4, .36), alpha(@green_4, .16)); color: @green_4; }.tile-battery .live-tile-icon { background-image: linear-gradient(to bottom, alpha(@yellow_5, .38), alpha(@yellow_5, .16)); color: @yellow_5; }.tile-temperature .live-tile-icon { background-image: linear-gradient(to bottom, alpha(@red_3, .34), alpha(@red_3, .14)); color: @red_2; }.tile-gpu .live-tile-icon { background-image: linear-gradient(to bottom, alpha(@blue_3, .34), alpha(@blue_3, .14)); color: @blue_2; }.tile-network .live-tile-icon { background-image: linear-gradient(to bottom, alpha(@purple_3, .36), alpha(@purple_3, .16)); color: @purple_2; }.live-tile-value { font-size: 26px; font-weight: 800; letter-spacing: -0.4px; font-feature-settings: "tnum"; }.hero-value { font-size: 44px; letter-spacing: -1px; font-feature-settings: "tnum"; }.insight-title { font-size: 15px; font-weight: 750; }.network-card-title, .network-interface-title, .network-live-title { font-size: 15px; font-weight: 750; color: @window_fg_color; }.network-budget-hero .network-card-value, .network-card-value { font-size: 30px; font-weight: 800; letter-spacing: -0.5px; }.network-usage-value, .network-rate-value { font-size: 22px; font-weight: 800; }.service-section-heading { font-size: 15px; font-weight: 750; margin-bottom: 8px; }.chart { font-size: 12px; }button.suggested-action, button.destructive-action { border-radius: 999px; padding-left: 16px; padding-right: 16px; }button.suggested-action { background-image: linear-gradient(to bottom, alpha(white, .16), alpha(white, 0)); box-shadow: 0 4px 14px alpha(@accent_bg_color, .34); }progressbar > trough, .network-progress trough { min-height: 8px; border-radius: 999px; background-color: alpha(@window_fg_color, .12); }progressbar > trough > progress, .network-progress progress { min-height: 8px; border-radius: 999px; background-image: linear-gradient(to right, alpha(@accent_bg_color, .70), @accent_bg_color); }.status-strip { border-radius: 14px; background-color: alpha(@accent_bg_color, .08); border: 1px solid alpha(@accent_bg_color, .20); }.navigation-sidebar > row { border-radius: 10px; margin: 1px 6px; }.navigation-sidebar > row:selected { background-color: alpha(@accent_bg_color, .22); }.navigation-sidebar > row:selected image { color: @accent_color; }.navigation-sidebar > row:selected label { font-weight: 700; }.attention-row { background-image: linear-gradient(to right, alpha(@warning_color, .13), alpha(@warning_color, 0) 45%); }.row-list > .startup-app-row, .row-list > .diagnostic-event, .service-section > .service-row { background: none; border: none; border-radius: 0; border-top: 1px solid alpha(@borders, .40); padding: 11px 18px; box-shadow: none; }.service-section > .service-row { padding: 9px 2px; }.row-list > .startup-app-row:first-child, .row-list > .diagnostic-event:first-child { border-top: none; }.row-list > label { padding: 12px 18px; }.sidebar-badge { background-color: @accent_bg_color; color: @accent_fg_color; border-radius: 999px; padding: 0 7px; font-size: 11px; font-weight: 800; min-height: 18px; }.sidebar-device-badge { background-color: alpha(@window_fg_color, .16); color: @window_fg_color; }.notification-unread label.title { font-weight: 800; }.health-banner { border-radius: 16px; padding: 14px 16px; border: 1px solid alpha(@borders, .5); background-color: @card_bg_color; box-shadow: inset 0 1px 0 alpha(white, .08), 0 1px 2px alpha(black, .10), 0 10px 26px alpha(black, .13); }.health-banner.health-attention { background-image: linear-gradient(135deg, alpha(@warning_color, .28), alpha(@warning_color, 0) 72%); border-color: alpha(@warning_color, .45); }.health-banner.health-attention image { color: @warning_color; }.health-banner.health-good { background-image: linear-gradient(135deg, alpha(@success_color, .28), alpha(@success_color, 0) 72%); border-color: alpha(@success_color, .45); }.health-banner.health-good image { color: @success_color; }.device-list { border-right: none; padding: 8px; background-color: @card_bg_color; background-image: linear-gradient(to bottom, alpha(@window_fg_color, .04), alpha(@window_fg_color, 0) 60%); border: 1px solid alpha(@borders, .55); border-radius: 18px; box-shadow: inset 0 1px 0 alpha(white, .07), 0 1px 2px alpha(black, .10), 0 10px 26px alpha(black, .13); }.device-list .navigation-sidebar { background: none; }.device-spark { border: 1px solid alpha(@accent_bg_color, .40); border-radius: 9px; padding: 2px; background-color: alpha(@accent_bg_color, .08); }.performance-table { border: 1px solid alpha(@borders, .55); border-radius: 18px; background-color: @card_bg_color; box-shadow: inset 0 1px 0 alpha(white, .07), 0 1px 2px alpha(black, .10), 0 10px 26px alpha(black, .13); }.panel-list { border-radius: 16px; box-shadow: inset 0 1px 0 alpha(white, .07), 0 1px 2px alpha(black, .10), 0 10px 26px alpha(black, .13); }
/* One quiet line under a page's description: how fresh the figures are, or what the page is doing. A problem is the only thing that colours it. */
.page-status { color: alpha(@window_fg_color, .68); font-size: 13px; line-height: 1.35; background-image: none; }
.page-status.health-good { color: alpha(@window_fg_color, .68); }
.page-status.health-attention { color: @warning_color; font-weight: 700; }
/* Cards laid out in a grid keep the page's own left and right edge: the theme's 3px around each grid cell pushed them inward of the cards above and below. */
flowbox > flowboxchild { padding: 0; }
/* The loading state: the cards' shapes in grey, pulsing slowly. */
@keyframes skeleton-pulse { 0% { opacity: .45; } 50% { opacity: 1; } 100% { opacity: .45; } }
.skeleton-card { padding: 20px 18px; }
.skeleton-bar { min-height: 11px; border-radius: 6px; background-color: alpha(@window_fg_color, .11); animation: skeleton-pulse 1.5s ease-in-out infinite; }
.skeleton-bar.skeleton-title { min-height: 15px; background-color: alpha(@window_fg_color, .17); }
/* A bar's caption sits clear above the bar instead of touching it. */
.live-tile-value.value-words { font-size: 17px; letter-spacing: 0; }.sidebar-top { margin: 0 8px 6px 8px; padding: 14px 0 14px 6px; border-bottom: 1px solid alpha(@borders, .6); }.sidebar-top.folded { padding: 12px 0 10px 0; }.sidebar-top button.flat:checked { background: none; }.sidebar-top button.flat:checked:hover { background: alpha(currentColor, .07); }.brand-name { font-size: 22px; font-weight: 900; letter-spacing: 1px; }.brand-px { color: #FDB900; }.brand-px.brand-px-light { color: #C98F00; }.brand-dot { min-width: 7px; min-height: 7px; border-radius: 99px; background-color: #2ec27e; }.brand-version { font-size: 11px; font-feature-settings: "tnum"; color: alpha(@window_fg_color, .50); margin-left: 13px; }.sidebar-group-line { margin: 8px 14px; }.navigation-sidebar > row .sidebar-icon { -gtk-icon-size: 18px; }.navigation-sidebar > row:hover .sidebar-icon { color: @accent_color; }.brand-stage { font-size: 9px; font-weight: 800; letter-spacing: .8px; padding: 0 6px; border-radius: 99px; color: #151515; background-color: #FDB900; }.sidebar-user { margin: 6px 8px 0 8px; padding: 12px 6px 14px 6px; border-top: 1px solid alpha(@borders, .6); }.sidebar-user-name { font-weight: 700; }.sidebar-user-role { font-size: 11px; color: alpha(@window_fg_color, .62); }.sidebar-user-shield { -gtk-icon-size: 12px; color: @success_color; }.system-strip { font-size: 13px; color: alpha(@window_fg_color, .72); }.settings-section-title { font-size: 26px; font-weight: 800; letter-spacing: -0.3px; }.settings-tabs { margin-top: 4px; }.speed-stars { font-size: 20px; letter-spacing: 2px; }.speed-stars.stars-1 { color: @error_color; }.speed-stars.stars-2, .speed-stars.stars-3 { color: @warning_color; }.speed-stars.stars-4, .speed-stars.stars-5 { color: @success_color; }.speed-stage { font-size: 12px; font-weight: 700; padding: 4px 12px; border-radius: 99px; background-color: alpha(@window_fg_color, .07); color: alpha(@window_fg_color, .55); }.speed-stage.active { background-color: @accent_bg_color; color: @accent_fg_color; }.speed-stage.done { background-color: alpha(@success_color, .18); color: @success_color; }.speed-now { font-weight: 700; font-size: 15px; }.speed-left { font-feature-settings: "tnum"; color: alpha(@window_fg_color, .72); font-weight: 600; }progressbar.speed-progress > trough { min-height: 14px; }progressbar.speed-progress > trough > progress { min-height: 14px; background-image: linear-gradient(to right, alpha(@accent_bg_color, .75), @accent_bg_color); }.brand-maker { font-size: 11px; font-weight: 700; letter-spacing: .3px; color: alpha(@window_fg_color, .62); }"""

MIN_WINDOW = (600, 420)        # the smallest window every page still works in (logical pixels, so screen scaling is already counted)
COMPACT_BELOW = 1440          # sp: under this width five Dashboard tiles (200 each) no longer fit one row beside the sidebar
COLLAPSE_BELOW = 820           # sp: under this width the sidebar folds away, so a page always gets at least 600 to itself


def initial_window_size(monitor_width: int, monitor_height: int) -> tuple[int, int, bool]:
    """(width, height, start maximized) for a screen of this size in logical pixels: what is left after the display's
    scaling, so a 1920×1080 screen at 200% counts as 960×540. The window never starts larger than the screen, grows a
    little on large screens, and starts maximized where it would nearly fill the screen anyway."""
    room_width, room_height = monitor_width - 64, monitor_height - 96            # the top bar, a dock, and room to see the window's edges
    width = min(max(int(monitor_width * 0.62), 1180), 1500, room_width); height = min(max(int(monitor_height * 0.72), 760), 960, room_height)
    return max(width, MIN_WINDOW[0]), max(height, MIN_WINDOW[1]), monitor_width < 1100 or monitor_height < 700


def smallest_monitor() -> tuple[int, int] | None:
    """The smallest connected screen, in logical pixels: the window may open on any of them, so it is sized for the smallest."""
    try:
        monitors = Gdk.Display.get_default().get_monitors()
        sizes = [(monitors.get_item(index).get_geometry().width, monitors.get_item(index).get_geometry().height) for index in range(monitors.get_n_items())]
    except (AttributeError, TypeError): return None
    sizes = [size for size in sizes if size[0] > 0 and size[1] > 0]
    return min(sizes, key=lambda size: size[0] * size[1]) if sizes else None


# The toolkit's own progress bars drawn like the charts' bars: one plain colour, fully rounded ends.
BAR_CSS = b"""
progressbar > trough, .network-progress trough { min-height: 10px; border-radius: 999px; background-color: alpha(@window_fg_color, .12); }
progressbar > trough > progress, .network-progress progress { min-height: 10px; border-radius: 999px; background-image: none; background-color: @accent_bg_color; }
"""
CSS = CSS + BAR_CSS


APP_ICON = "io.github.pixilsoftware.PXCenter"
SOURCE_ICONS = Path(__file__).resolve().parent.parent / "data" / "icons"   # run from the project folder, before any install
OWN_ICONS = Path(__file__).resolve().parent / "icons"   # the menu's icons travel with the code, so a pull or an update brings them


def brand_mark() -> Gtk.Widget:
    """The logo and the name, large, at the top of the sidebar: "PX" in the logo's yellow, and the logo's green dot
    beside the maker's name. The yellow is deeper on a light background, where the logo's own is too pale to read."""
    box = Gtk.Box(spacing=12); box.add_css_class("brand-block")
    logo = Gtk.Image.new_from_icon_name(APP_ICON); logo.set_pixel_size(50); logo.set_valign(Gtk.Align.CENTER); box.append(logo)
    words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, valign=Gtk.Align.CENTER)
    name = Gtk.Box(); first = Gtk.Label(label="PX"); first.add_css_class("brand-name"); first.add_css_class("brand-px")
    rest = Gtk.Label(label="-CENTER"); rest.add_css_class("brand-name"); name.append(first); name.append(rest); words.append(name)
    maker = Gtk.Box(spacing=6); dot = Gtk.Box(valign=Gtk.Align.CENTER); dot.add_css_class("brand-dot"); maker.append(dot)
    maker_name = Gtk.Label(label="by Pixil Software", xalign=0); maker_name.add_css_class("brand-maker"); maker.append(maker_name); words.append(maker)
    version = f"Version {__version__}"   # where it runs from (the project folder or the package) is said in Settings
    version_line = Gtk.Box(spacing=6); version_label = Gtk.Label(label=version, xalign=0); version_label.add_css_class("brand-version"); version_line.append(version_label)
    stage = Gtk.Label(label=STAGE.upper(), valign=Gtk.Align.CENTER); stage.add_css_class("brand-stage"); stage.set_tooltip_text("Still being tested: use it at your own risk")
    version_line.append(stage); words.append(version_line)
    box.append(words)
    box.update_property([Gtk.AccessibleProperty.LABEL], [f"PX-CENTER by Pixil Software, {version} {STAGE}"])
    style = Adw.StyleManager.get_default()
    def follow(*_args: object) -> None:
        if style.get_dark(): first.remove_css_class("brand-px-light")
        else: first.add_css_class("brand-px-light")
    style.connect("notify::dark", follow); follow()
    box.logo, box.words = logo, words
    return box


def account_role(groups=os.getgroups, name_of=None) -> str:
    """"Administrator" for an account Fedora lets use administrator rights (the wheel group), else "Standard account"."""
    import grp
    name_of = name_of or (lambda gid: grp.getgrgid(gid).gr_name)
    names = set()
    for gid in groups():
        try: names.add(name_of(gid))
        except (KeyError, OSError): pass
    return "Administrator" if "wheel" in names else "Standard account"


def user_badge() -> Gtk.Widget:
    """Who is using the app, at the bottom of the side menu: their picture (or initials) in a circle, their name, and
    whether the account is an administrator. Their own photo is the one GNOME's Settings keeps for them, when readable."""
    login = GLib.get_user_name(); name = GLib.get_real_name()
    if not name or name == "Unknown": name = login
    role = account_role()
    box = Gtk.Box(spacing=10); box.add_css_class("sidebar-user")
    avatar = Adw.Avatar(size=36, text=name, show_initials=True)
    photo = Path("/var/lib/AccountsService/icons") / login
    try:
        if photo.is_file(): avatar.set_custom_image(Gdk.Texture.new_from_filename(str(photo)))
    except (GLib.Error, OSError): pass   # initials instead
    box.append(avatar)
    words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, valign=Gtk.Align.CENTER, hexpand=True)
    who = Gtk.Label(label=name, xalign=0, ellipsize=Pango.EllipsizeMode.END); who.add_css_class("sidebar-user-name"); words.append(who)
    what = Gtk.Box(spacing=4)
    if role == "Administrator": shield = Gtk.Image.new_from_icon_name("ph-shield-check-fill-symbolic"); shield.add_css_class("sidebar-user-shield"); what.append(shield)
    kind = Gtk.Label(label=role, xalign=0, ellipsize=Pango.EllipsizeMode.END); kind.add_css_class("sidebar-user-role"); what.append(kind); words.append(what)
    box.append(words); box.set_tooltip_text(f"{name} · {role}")
    box.update_property([Gtk.AccessibleProperty.LABEL], [f"Signed in as {name}, {role}"])
    box.words = words
    return box


FOLDED_WIDTH = 76   # the side menu folded to its icons: wide enough for an icon and a count beside it


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application) -> None:
        super().__init__(application=application, title="PX-CENTER"); self.set_size_request(*MIN_WINDOW); self.navigation = NavigationState()
        width, height, fill = initial_window_size(*(smallest_monitor() or (1920, 1080)))
        self.set_default_size(width, height)
        if fill: self.maximize()
        self.stack = Gtk.Stack(vexpand=True, transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.dashboard = DashboardView(navigate=self._navigate_to); self.startup_check = StartupView(); self.performance = PerformanceView(); self.storage = StorageView(); self.updates = UpdatesView(); self.services = ServicesView(); self.hardware = HardwareView(); self.network = NetworkView(); self.diagnostics = DiagnosticsView(); self.startup_apps = StartupAppsView(); self.software = SoftwareView(); self.settings = SettingsView(); self.disk_health = DiskHealthView(); self.sensors = SensorsView(); self.maintenance = MaintenanceView()
        self.center = NotificationCenter(); self._first_batch = not self.center.path.exists()  # a first run lists what it finds without a burst of desktop pop-ups
        self.notifications = NotificationsView(self.center, self._navigate_to)
        self.diagnostics.navigate = self._navigate_to   # a message's "Open …" button goes to the page that helps
        self.security = SecurityView(); self.security.navigate = self._navigate_to
        self.drivers = DriversView(); self.drivers.navigate = self._navigate_to
        self.backup = BackupView()
        self._pages = (("dashboard", "Dashboard", self.dashboard), ("startup", "Startup Check", self.startup_check), ("performance", "Performance", self.performance), ("storage", "Storage & Cleanup", self.storage), ("updates", "System Updates", self.updates), ("services", "System Services", self.services), ("hardware", "Hardware & Battery", self.hardware), ("network", "Network", self.network), ("diagnostics", "Diagnostics & Logs", self.diagnostics), ("startup_apps", "Startup Applications", self.startup_apps), ("software", "Installed Software", self.software), ("settings", "Settings", self.settings), ("disk_health", "Disk Health", self.disk_health), ("sensors", "Sensors", self.sensors), ("maintenance", "Maintenance", self.maintenance), ("notifications", "Notifications", self.notifications), ("security", "Security", self.security), ("drivers", "Drivers", self.drivers), ("backup", "Backup", self.backup))
        for name, title, child in self._pages: self.stack.add_titled(child, name, title)
        # Sidebar navigation (approved Proposal B): grouped pages with icons, collapsing below 720sp.
        self._rows: dict[str, Gtk.ListBoxRow] = {}
        self.sidebar_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.BROWSE); self.sidebar_list.add_css_class("navigation-sidebar")
        self.sidebar_list.set_header_func(self._sidebar_header)
        titles = {name: title for name, title, _child in self._pages}
        for group, entries in NAVIGATION_GROUPS:
            for name, icon_name in entries:
                row = Gtk.ListBoxRow(); row.page_name = name; row.group = group
                icon = Gtk.Image.new_from_icon_name(f"{icon_name}-symbolic"); icon.add_css_class("sidebar-icon")
                box = Gtk.Box(spacing=12); box.append(icon); row.icon, row.icon_name, row.hovered = icon, icon_name, False
                hover = Gtk.EventControllerMotion(); row.add_controller(hover)
                hover.connect("enter", lambda _c, _x, _y, row=row: self._hover(row, True)); hover.connect("leave", lambda _c, row=row: self._hover(row, False))
                label = Gtk.Label(label=SIDEBAR_TITLES.get(name, titles[name]), xalign=0, ellipsize=Pango.EllipsizeMode.END, hexpand=True); box.append(label)
                if name == "notifications":  # how many are new, beside the page's name
                    self.badge = Gtk.Label(); self.badge.add_css_class("sidebar-badge"); self.badge.set_valign(Gtk.Align.CENTER); self.badge.set_visible(False); box.append(self.badge)
                if name == "storage":  # how many external drives are connected, beside the page that ejects them
                    self.device_badge = Gtk.Label(); self.device_badge.add_css_class("sidebar-badge"); self.device_badge.add_css_class("sidebar-device-badge")
                    self.device_badge.set_valign(Gtk.Align.CENTER); self.device_badge.set_visible(False); box.append(self.device_badge)
                row.set_child(box); row.update_property([Gtk.AccessibleProperty.LABEL], [titles[name]]); row.title, row.label, row.box = titles[name], label, box
                self.sidebar_list.append(row); self._rows[name] = row
        self.sidebar_list.connect("row-selected", self._on_sidebar_row_selected)
        # External drives: a mark beside Storage while one is connected, and a notification when one is plugged in.
        self._volumes = Gio.VolumeMonitor.get()   # the desktop's own drive list, the one the Files app uses
        self._volumes.connect("drive-connected", self._on_drive_connected)
        for signal in ("drive-disconnected", "drive-changed"): self._volumes.connect(signal, lambda *_args: self._update_device_badge())
        self._update_device_badge()   # drives already connected when the app opens get the mark, not a notification
        sidebar_scroll = Gtk.ScrolledWindow(vexpand=True); sidebar_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC); sidebar_scroll.set_child(self.sidebar_list)
        # The side menu folds to its icons (button or F9) and the page takes the width; the choice is kept for next time.
        from px_center.settings import load_settings
        self._folded = load_settings().sidebar_folded
        fold = Gio.SimpleAction.new_stateful("fold-menu", None, GLib.Variant.new_boolean(self._folded))
        fold.connect("change-state", self._on_fold); self.add_action(fold)
        self.fold_button = Gtk.ToggleButton(icon_name="ph-caret-double-left-bold-symbolic", action_name="win.fold-menu", valign=Gtk.Align.START)
        self.fold_button.add_css_class("flat"); self.fold_button.add_css_class("circular")
        self.fold_button.set_tooltip_text("Fold or unfold the menu (F9)"); self.fold_button.update_property([Gtk.AccessibleProperty.LABEL], ["Fold the side menu to its icons"])
        # The menu's top is its title bar: the logo where the empty bar was, the fold button beside it, and the window's
        # own buttons when the desktop puts them on the left. It still moves the window when dragged.
        self.sidebar_top = Gtk.Box(spacing=6); self.sidebar_top.add_css_class("sidebar-top")
        self.sidebar_top.append(Gtk.WindowControls(side=Gtk.PackType.START))
        self.brand = brand_mark(); self.brand.set_hexpand(True); self.sidebar_top.append(self.brand); self.sidebar_top.append(self.fold_button)
        sidebar_toolbar = Adw.ToolbarView(); sidebar_toolbar.add_top_bar(Gtk.WindowHandle(child=self.sidebar_top)); sidebar_toolbar.set_content(sidebar_scroll)
        self.user = user_badge(); sidebar_toolbar.add_bottom_bar(self.user)
        self.sidebar_page = Adw.NavigationPage(title="PX-CENTER", child=sidebar_toolbar)
        self.content_header = Adw.HeaderBar(); self.content_header.set_show_title(False)  # each page shows its own large title
        self.refresh_button = LabeledButton("Refresh", "view-refresh-symbolic"); self.refresh_button.set_tooltip_text("Refresh Dashboard"); self.refresh_button.connect("clicked", self._refresh_dashboard)
        self.customize_button = LabeledButton("Customize", "document-edit-symbolic"); self.customize_button.set_tooltip_text("Choose which tiles and cards the Dashboard shows"); self.customize_button.connect("clicked", self._customize_dashboard)
        dashboard_actions = Gtk.Box(spacing=6); dashboard_actions.append(self.customize_button); dashboard_actions.append(self.refresh_button)
        # Each page's primary action lives in the content header; only the visible page's action is shown.
        self._header_actions: dict[str, Gtk.Widget] = {"dashboard": dashboard_actions}
        for name, _title, child in self._pages:
            action = getattr(child, "header_action", None)
            if action is not None: self._header_actions[name] = action
        for action in self._header_actions.values(): action.set_visible(False); self.content_header.pack_end(action)
        dashboard_actions.set_visible(True)
        content_toolbar = Adw.ToolbarView(); content_toolbar.add_top_bar(self.content_header); content_toolbar.set_content(self.stack)
        self.content_page = Adw.NavigationPage(title="Dashboard", child=content_toolbar)
        self.split_view = Adw.NavigationSplitView(sidebar=self.sidebar_page, content=self.content_page, min_sidebar_width=220, max_sidebar_width=260)
        self.set_content(self.split_view)
        self.split_view.connect("notify::collapsed", lambda *_args: self._apply_fold()); self._apply_fold()
        # Width classes. Only one Adw.Breakpoint applies at a time (the last matching one), so each
        # breakpoint names its Dashboard layout and the narrowest one also collapses the sidebar.
        self._dashboard_layouts: dict[Adw.Breakpoint, str] = {}
        for condition, layout in (("max-width: 1500sp", "medium"), (f"max-width: {COMPACT_BELOW}sp", "compact"), ("max-width: 1100sp", "narrow"), (f"max-width: {COLLAPSE_BELOW}sp", "narrow")):
            breakpoint = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(condition)); self._dashboard_layouts[breakpoint] = layout
            if condition == f"max-width: {COLLAPSE_BELOW}sp": breakpoint.add_setter(self.split_view, "collapsed", True)
            # Apps: below 1500sp the side panel floats over the table; below 1100sp PID and Swap columns hide (PID stays in the panel).
            apps = self.performance.apps
            breakpoint.add_setter(apps.split, "collapsed", True)
            if layout == "narrow":
                breakpoint.add_setter(apps.columns["pid"], "visible", False); breakpoint.add_setter(apps.columns["swap"], "visible", False)
            self.add_breakpoint(breakpoint)
        self.connect("notify::current-breakpoint", self._on_breakpoint_changed)
        self.stack.connect("notify::visible-child-name", self._on_page_changed); self.connect("close-request", self._on_close)
        self.connect("notify::suspended", self._on_suspended)
        self.sidebar_list.select_row(self._rows["dashboard"])
        self.connect("map", self._keep_focus_off_labels)
        self.dashboard.check_results = lambda: (self.updates.last_check, self.startup_check.last_result, self.diagnostics.last_scan)
        for view in (self.updates, self.startup_check, self.diagnostics): view.on_result = self.dashboard._show_checks
        self.dashboard.disk_results = lambda: self.disk_health._scan
        # The Dashboard's buttons: each opens its page, which starts the work or lists what to choose from.
        def check_updates() -> None:
            self._navigate_to("updates"); self.updates.check(True)
        def back_up() -> None:
            self._navigate_to("backup")
            if self.backup.backup_button.get_sensitive(): self.backup._ask_backup()   # with no place chosen yet, the page says so
        self.dashboard.on_check_updates = check_updates; self.dashboard.on_back_up = back_up
        self.dashboard.on_free_space = lambda: self._navigate_to("maintenance")
        self.disk_health.on_result = self.dashboard._show_checks
        self.dashboard.maintenance_results = lambda: (self.maintenance.last_firmware, self.maintenance.last_cleanup, self.maintenance.latest_release)
        def maintenance_loaded() -> None:
            self.dashboard.cleanup_held = False; self.dashboard._show_checks()
        def maintenance_held() -> None:   # its reads wait for package work started elsewhere: the Dashboard says waiting, not measuring
            self.dashboard.cleanup_held = True; self.dashboard._show_checks()
        self.maintenance.on_loaded = maintenance_loaded; self.maintenance.on_held = maintenance_held
        self.services.open_logs = self._open_service_logs
        self.dashboard.on_attention = self._on_attention; self.notifications.on_changed = self._update_badge; self._update_badge()
        self.dashboard.set_monitoring(True)
        settings = load_settings()
        if settings.startup_checks or settings.check_new_fedora:
            # Once per opening, a few seconds in so the window appears first: local data only.
            self._startup_check_source = GLib.timeout_add_seconds(STARTUP_CHECK_DELAY, self.run_startup_checks)
            self.connect("destroy", lambda *_a: self._cancel_startup_checks())
    def _cancel_startup_checks(self) -> None:
        source = getattr(self, "_startup_check_source", None)
        if source: GLib.source_remove(source); self._startup_check_source = None
    def run_startup_checks(self) -> bool:
        """Fill the Dashboard's Quick look: cached updates, last startup time, errors this boot."""
        self._startup_check_source = None
        settings = load_settings()
        if settings.check_new_fedora: self.maintenance.check_release_quietly()  # opt-in: the only check that goes online
        if not settings.startup_checks: return GLib.SOURCE_REMOVE
        self.dashboard.checks_started()
        self.updates.check_in_background()
        if self.startup_check.last_result is None: self.startup_check._start()
        self.diagnostics.load_in_background()
        if self.disk_health._scan is None: self.disk_health.refresh()  # drive health for "Needs attention"
        if not self.maintenance._loaded: self.maintenance.load()  # firmware and space to free, read locally
        return GLib.SOURCE_REMOVE
    def _keep_focus_off_labels(self, *_args: object) -> None:
        # Selectable labels can receive initial focus, which selects their text or shows a caret.
        focus = self.get_focus()
        if focus is None or isinstance(focus, Gtk.Label):
            row = self.sidebar_list.get_selected_row()
            if row is not None: row.grab_focus()
    def _refresh_dashboard(self, *_args: object) -> None:
        self.dashboard.refresh()
    def _customize_dashboard(self, *_args: object) -> None:
        def apply(tiles: tuple[str, ...], cards: tuple[str, ...]) -> None:
            saved = update_settings(dashboard_tiles=tiles, dashboard_cards=cards)
            self.dashboard.set_choices(saved.dashboard_tiles, saved.dashboard_cards)
        CustomizeDialog(self.dashboard.tile_order, self.dashboard.card_order, apply).present(self)
    def _on_breakpoint_changed(self, *_args: object) -> None:
        self.dashboard.set_layout(self._dashboard_layouts.get(self.get_current_breakpoint(), "wide"))
    def page_names(self) -> tuple[str, ...]:
        return tuple(name for name, _title, _view in self._pages)
    def _navigate_to(self, page: str) -> None:
        self.stack.set_visible_child_name(page)
    def _open_service_logs(self, service: str) -> None:
        """Diagnostics & Logs, already filtered to one service and loading."""
        self.diagnostics.service.set_text(service); self.stack.set_visible_child_name("diagnostics"); self.diagnostics.load()
    def _update_badge(self) -> None:
        unread = self.center.unread
        self.badge.set_label(str(unread) if unread < 100 else "99+"); self.badge.set_visible(unread > 0)
        self._rows["notifications"].update_property([Gtk.AccessibleProperty.LABEL], [f"Notifications, {unread} new" if unread else "Notifications"])
    def _update_device_badge(self) -> None:
        try: count = len(external_drives(self._volumes))
        except Exception: count = 0   # the desktop's drive list is unavailable: no mark
        self.device_badge.set_label(str(count)); self.device_badge.set_visible(count > 0)
        self.device_badge.set_tooltip_text(f"{plural(count, 'external drive')} connected" if count else None)
        title = self._rows["storage"].page_title if hasattr(self._rows["storage"], "page_title") else "Storage & Cleanup"
        self._rows["storage"].update_property([Gtk.AccessibleProperty.LABEL], [f"{title}, {plural(count, 'external drive')} connected" if count else title])
    def _on_drive_connected(self, _monitor, drive) -> None:
        """An external drive was plugged in while the app is open: list it in Notifications, mark Storage, and say so on the desktop when allowed."""
        self._update_device_badge()
        try: external, name = is_external(drive), drive.get_name()
        except Exception: return
        settings = load_settings(); now = datetime.now()
        if not external or "devices" not in enabled_categories(settings): return
        item = self.center.record(connected_condition(name), now)
        if self.stack.get_visible_child_name() == "notifications": self.notifications.render()
        self._update_badge()
        if settings.notify_desktop and not in_quiet_hours(now, settings.quiet_hours, settings.quiet_from, settings.quiet_to):
            threading.Thread(target=notify, args=(item.title, item.body), daemon=True).start()
    def _on_attention(self, items) -> None:
        """The Dashboard's checks, turned into notifications: recorded once each, and shown on the desktop when allowed."""
        settings = load_settings(); now = datetime.now()
        added = self.center.consider(conditions_from(items), enabled_categories(settings), now)
        if not added: return
        if self.stack.get_visible_child_name() == "notifications": self.notifications.render()
        self._update_badge()
        first, self._first_batch = self._first_batch, False
        if first or not settings.notify_desktop or not self.get_mapped(): return
        quiet = in_quiet_hours(now, settings.quiet_hours, settings.quiet_from, settings.quiet_to)
        for item in added:
            if quiet and item.category not in URGENT_CATEGORIES: continue
            threading.Thread(target=notify, args=(item.title, item.body), daemon=True).start()
    def _sidebar_header(self, row: Gtk.ListBoxRow, before: Gtk.ListBoxRow | None) -> None:
        if before is not None and before.group == row.group:
            row.set_header(None); return
        if self._shows_folded():   # folded: a thin line between groups instead of their names
            if before is None: row.set_header(None)
            else: line = Gtk.Separator(); line.add_css_class("sidebar-group-line"); row.set_header(line)
            return
        heading = Gtk.Label(label=row.group, xalign=0); heading.add_css_class("sidebar-group-heading"); row.set_header(heading)
    def _shows_folded(self) -> bool:
        """Folded to icons, unless the window is so narrow that the menu is a page of its own (then it shows in full)."""
        return getattr(self, "_folded", False) and not (hasattr(self, "split_view") and self.split_view.get_collapsed())
    def _on_fold(self, action: Gio.SimpleAction, value: GLib.Variant) -> None:
        action.set_state(value); self._folded = value.get_boolean(); self._apply_fold()
        from px_center.settings import update_settings
        try: update_settings(sidebar_folded=self._folded)
        except OSError: pass   # the menu still folds; it opens unfolded next time
    def _apply_fold(self) -> None:
        folded = self._shows_folded()
        self.fold_button.set_visible(not self.split_view.get_collapsed())   # narrow windows have their own back button
        width = FOLDED_WIDTH if folded else None
        self.split_view.set_min_sidebar_width(width or 220); self.split_view.set_max_sidebar_width(width or 260)
        for row in self._rows.values():
            row.label.set_visible(not folded); row.box.set_halign(Gtk.Align.CENTER if folded else Gtk.Align.FILL)
            row.set_tooltip_text(row.title if folded else None)
        self.brand.words.set_visible(not folded); self.brand.logo.set_pixel_size(40 if folded else 50); self.brand.set_halign(Gtk.Align.CENTER if folded else Gtk.Align.FILL)
        self.sidebar_top.set_orientation(Gtk.Orientation.VERTICAL if folded else Gtk.Orientation.HORIZONTAL)   # folded: the button under the logo
        self.fold_button.set_halign(Gtk.Align.CENTER if folded else Gtk.Align.END)
        self.fold_button.set_icon_name(f"ph-caret-double-{'right' if folded else 'left'}-bold-symbolic")   # points the way the menu will go
        self.user.words.set_visible(not folded); self.user.set_halign(Gtk.Align.CENTER if folded else Gtk.Align.FILL)
        if folded: self.sidebar_top.add_css_class("folded")
        else: self.sidebar_top.remove_css_class("folded")
        self.sidebar_list.invalidate_headers()
    def _paint(self, row: Gtk.ListBoxRow) -> None:
        """Filled while the pointer is on it or its page is open; an outline otherwise."""
        filled = row.hovered or self.sidebar_list.get_selected_row() is row
        row.icon.set_from_icon_name(f"{row.icon_name}{'-fill' if filled else ''}-symbolic")
    def _hover(self, row: Gtk.ListBoxRow, inside: bool) -> None:
        row.hovered = inside; self._paint(row)
    def _on_sidebar_row_selected(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        for each in self._rows.values(): self._paint(each)
        if row is None: return
        if self.stack.get_visible_child_name() != row.page_name: self.stack.set_visible_child_name(row.page_name)
        self.split_view.set_show_content(True)
    def _on_page_changed(self, _stack: Gtk.Stack, _property: object) -> None:
        page = self.stack.get_visible_child_name()
        row = self._rows.get(page)
        if row is not None and self.sidebar_list.get_selected_row() is not row: self.sidebar_list.select_row(row)
        self.content_page.set_title(next((title for name, title, _child in self._pages if name == page), "PX-CENTER"))
        if page == "startup": self.navigation.show_startup()
        elif page == "performance": self.navigation.show_performance()
        elif page == "storage": self.navigation.show_storage()
        elif page == "updates": self.navigation.show_updates()
        elif page == "services": self.navigation.show_services()
        elif page == "hardware": self.navigation.show_hardware()
        elif page == "network": self.navigation.show_network()
        elif page == "diagnostics": self.navigation.show_diagnostics()
        elif page == "startup_apps": self.navigation.show_startup_apps()
        elif page == "software": self.navigation.show_software()
        elif page in ("disk_health", "sensors", "settings", "maintenance", "notifications", "security", "drivers", "backup"): self.navigation.show(page)
        else: self.navigation.show_dashboard()
        self._keep_focus_off_labels()
        for name, action in self._header_actions.items(): action.set_visible(name == page)
        self._set_live_pages(page)
        self.storage.set_active(page == "storage")
        self.updates.set_active(page == "updates")
        self.services.set_active(page == "services")
        self.diagnostics.set_active(page == "diagnostics")
        self.startup_apps.set_active(page == "startup_apps")
        self.software.set_active(page == "software")
        self.settings.set_active(page == "settings")
        self.disk_health.set_active(page == "disk_health")
        self.maintenance.set_active(page == "maintenance")
        self.notifications.set_active(page == "notifications")
        self.security.set_active(page == "security")
        self.drivers.set_active(page == "drivers")
        self.backup.set_active(page == "backup")
    def _set_live_pages(self, page: str | None) -> None:
        """The pages that read every few seconds run only while shown and while the window is
        not minimized or hidden (GTK reports that as "suspended")."""
        if page is not None and self.get_property("suspended"): page = None
        self.dashboard.set_monitoring(page == "dashboard")
        self.performance.set_monitoring(page == "performance")
        self.hardware.set_active(page == "hardware")
        self.network.set_active(page == "network")
        self.sensors.set_active(page == "sensors")
    def _on_suspended(self, *_args: object) -> None:
        self._set_live_pages(self.stack.get_visible_child_name())
    def _on_close(self, *_args: object) -> bool:
        if CHANGES.current and not getattr(self, "_close_anyway", False):
            dialog = Adw.AlertDialog(heading="A change is still running", body=f"{CHANGES.current}. The step running now finishes on its own, but any remaining steps are skipped if you close PX-CENTER.")
            dialog.add_response("close", "Close Anyway"); dialog.add_response("keep", "Keep Open")
            dialog.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE); dialog.set_default_response("keep"); dialog.set_close_response("keep")
            dialog.connect("response", lambda _d, response: (setattr(self, "_close_anyway", True), self.close()) if response == "close" else None)
            dialog.present(self); return True
        if self.backup.working and not getattr(self, "_stop_backup", False):
            dialog = Adw.AlertDialog(heading="A backup is still running", body="If you close PX-CENTER now, the backup stops. What was already copied is kept, and the next backup carries on from there.")
            dialog.add_response("close", "Stop and Close"); dialog.add_response("keep", "Keep Open")
            dialog.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE); dialog.set_default_response("keep"); dialog.set_close_response("keep")
            dialog.connect("response", lambda _d, response: (setattr(self, "_stop_backup", True), self.close()) if response == "close" else None)
            dialog.present(self); return True
        self.backup.shutdown()
        self._cancel_startup_checks()
        self.dashboard.set_monitoring(False)
        self.performance.set_monitoring(False)
        self.storage.set_active(False)
        self.updates.set_active(False)
        self.services.set_active(False)
        self.hardware.set_active(False)
        self.network.shutdown()
        self.diagnostics.set_active(False)
        self.startup_apps.set_active(False)
        self.software.set_active(False)
        self.disk_health.set_active(False)
        self.sensors.set_active(False)
        return False

class PXCenter(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.connect("startup", self._on_startup); self.connect("activate", self._on_activate); self.connect("command-line", self._on_command_line)
    def _on_startup(self, _application: Adw.Application) -> None:
        provider = Gtk.CssProvider(); provider.load_from_data(CSS); display = Gdk.Display.get_default()
        if display is not None: Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        if display is not None:
            for folder in (SOURCE_ICONS, OWN_ICONS):
                if folder.is_dir(): Gtk.IconTheme.get_for_display(display).add_search_path(str(folder))
        self.set_accels_for_action("win.fold-menu", ["F9"])
    def _main_window(self) -> MainWindow | None:
        return next((window for window in self.get_windows() if isinstance(window, MainWindow)), None)
    def _on_activate(self, application: Adw.Application) -> None:
        window = self._main_window()
        first = window is None
        if window is None: window = MainWindow(application)
        window.present()
        if first: self._ask_terms(window)

    def _ask_terms(self, window) -> None:
        """The terms of use, accepted once before anything else is offered; Quit closes the app."""
        from px_center import terms
        from px_center.settings import load_settings, update_settings
        def go_on() -> None: GLib.timeout_add(1500, lambda: (self._offer_setup(window), GLib.SOURCE_REMOVE)[1])
        if terms.accepted(load_settings()): go_on(); return
        def accept() -> None:
            try: update_settings(terms_accepted=terms.record())
            except OSError: pass   # asked again next time, nothing else changes
            go_on()
        terms.TermsDialog(accept, self.quit).present(window)

    def _offer_setup(self, window, forced: bool = False) -> None:
        """When the app opens: if this computer is missing a permission or the top bar extension, say so once, in a small
        window that gives them all in one go. Nothing is shown when nothing is missing, or after "Don't Ask Again"."""
        from px_center.settings import load_settings, update_settings
        settings = load_settings()
        if not forced and settings.setup_never_ask: return
        offer_login = not settings.login_offered and not forced   # suggested once, on the first run
        def work() -> None:
            from px_center import setup_check
            gaps = setup_check.find_gaps(offer_login=offer_login)
            GLib.idle_add(lambda: (self._show_setup(window, gaps, forced), GLib.SOURCE_REMOVE)[1])
        threading.Thread(target=work, daemon=True).start()

    def _show_setup(self, window, gaps, forced: bool) -> None:
        from px_center.settings import update_settings
        if not gaps:
            if forced:
                from px_center.task_panel import notice
                notice(window, "Nothing is missing", "Every permission this app can use is given, and the top bar extension is up to date.")
            return
        if any(gap.key == "login" for gap in gaps):
            try: update_settings(login_offered=True)
            except OSError: pass
        from px_center.setup_dialog import SetupDialog
        SetupDialog(gaps, lambda: update_settings(setup_never_ask=True)).present(window)
    def _on_command_line(self, _application: Adw.Application, command_line: Gio.ApplicationCommandLine) -> int:
        # "--mini" (the former Mini View, still sent by an older top bar extension) opens the window like any start.
        arguments = command_line.get_arguments()[1:]
        self.activate()
        # "--page=NAME" (a click on a desktop widget or the top bar's attention row) opens straight on that page.
        page = next((argument.split("=", 1)[1] for argument in arguments if argument.startswith("--page=")), None)
        window = self._main_window()
        if page and window is not None and page in window.page_names(): window._navigate_to(page)
        # "--check-updates" (the top bar menu's Check for Updates) also asks the update sources for a fresh list.
        if "--check-updates" in arguments and window is not None: window.updates.check(True)
        return 0

def main() -> int:
    from px_center.migration import move_old_data
    move_old_data()       # settings and history kept under the former name (My Fedora Center) come along, once
    install_error_log()   # an error nobody caught is kept for the problem report, not only printed where nobody looks
    GLib.set_prgname(APP_ID); GLib.set_application_name("PX-CENTER")  # names announced by screen readers and the shell
    return PXCenter().run(sys.argv)
if __name__ == "__main__": raise SystemExit(main())
