import datetime as dt
from decimal import Decimal

from ninja import Schema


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


class TrafficSummaryOut(Schema):
    totals: TrafficTotalsOut
    campaigns: list[TrafficCampaignOut]
    months: list[TrafficMonthOut]
