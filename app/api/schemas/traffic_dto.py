import datetime as dt
from decimal import Decimal

from ninja import Schema
from pydantic import Field

from apps.integrations.models import TrafficPlatform


class TrafficParams(Schema):
    start: dt.date | None = None  # default: first day of the current month
    end: dt.date | None = None  # default: today
    company_id: int | None = None  # filters sales and charges; the Meta spend is the whole ad account


class TrafficTotalsOut(Schema):
    spend: Decimal
    impressions: int
    clicks: int
    leads: int
    conversations: int
    cost_per_lead: Decimal | None
    sales_count: int
    sales_amount: Decimal
    roas: Decimal | None
    cost_per_sale: Decimal | None
    charged: Decimal
    all_sales_count: int  # every sale of the period, not only the ones from ads
    all_sales_amount: Decimal
    all_roas: Decimal | None


class TrafficCampaignOut(Schema):
    id: str
    name: str
    spend: Decimal
    impressions: int
    clicks: int
    leads: int
    conversations: int
    cost_per_lead: Decimal | None
    sales_count: int
    sales_amount: Decimal


class TrafficMonthOut(Schema):
    month: str  # YYYY-MM
    spend: Decimal
    leads: int
    conversations: int
    sales_count: int
    sales_amount: Decimal
    roas: Decimal | None


class TrafficSaleOut(Schema):
    id: int
    date: dt.date
    contact_name: str
    amount: Decimal
    is_traffic: bool
    campaign_id: str  # '' = not from an ad, or the ad is not known
    campaign_name: str
    month: str  # YYYY-MM


class TrafficChargeOut(Schema):
    id: int
    date: dt.date
    amount: Decimal


class TrafficSummaryOut(Schema):
    totals: TrafficTotalsOut
    campaigns: list[TrafficCampaignOut]
    months: list[TrafficMonthOut]
    sales: list[TrafficSaleOut]
    charges: list[TrafficChargeOut]


class TrafficBudgetConfigOut(Schema):
    thresholds: list[int]
    google_subgroup_id: int | None


class TrafficBudgetStatusOut(Schema):
    platform: TrafficPlatform
    label: str
    budget: Decimal | None
    budget_from: dt.date | None
    spent: Decimal | None
    percent: Decimal | None
    alerted: list[int]


class TrafficBudgetOut(Schema):
    id: int
    platform: TrafficPlatform
    month: dt.date
    amount: Decimal


class TrafficBudgetOverviewOut(TrafficBudgetConfigOut):
    status: list[TrafficBudgetStatusOut]
    budgets: list[TrafficBudgetOut]


class TrafficBudgetConfigIn(Schema):
    thresholds: list[int]
    google_subgroup_id: int | None = None


class TrafficBudgetIn(Schema):
    platform: TrafficPlatform
    month: dt.date
    amount: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
