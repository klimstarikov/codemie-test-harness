# Copyright 2026 EPAM Systems, Inc. (“EPAM”)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""CLI Analytics money of a project whose sessions are priced in different ways: one at
the prices its CLI sent, one at the platform catalog and one not at all. Every view shows
the same cost, and a total that misses a session's cost says so."""

import pytest
from hamcrest import all_of, assert_that, close_to, equal_to, has_entries, has_length

from codemie_test_harness.tests.test_data.cli_analytics_test_data import (
    COST_TOLERANCE,
    MEMBER,
    OWNER,
    day_window,
    session_catalog_cost,
)
from codemie_test_harness.tests.test_data.cli_price_meta_test_data import (
    CATALOG_PRICED,
    CLI_PRICED,
    UNPRICED,
    cli_rates,
    get_mixed_pricing_seeds,
)


@pytest.fixture(scope="module")
def mixed_sessions(seed_cli_sessions, cache_cost_model):
    """The three sessions, the only ones of the module's project, keyed by how they are
    priced."""
    return seed_cli_sessions(get_mixed_pricing_seeds(*cache_cost_model))


@pytest.fixture(scope="module")
def expected_costs(cache_cost_model, mixed_sessions):
    """Cost of each session, keyed as ``mixed_sessions``."""
    _, catalog = cache_cost_model
    return {
        CLI_PRICED: session_catalog_cost(
            mixed_sessions[CLI_PRICED], cli_rates(catalog)
        ),
        CATALOG_PRICED: session_catalog_cost(mixed_sessions[CATALOG_PRICED], catalog),
        UNPRICED: 0.0,
    }


@pytest.fixture
def filters(cli_analytics_project):
    return {"projects": cli_analytics_project, **day_window().params()}


def _exactly(costs: dict[str, float]):
    """Matches a dict with these keys only, each cost within the tolerance."""
    return all_of(
        has_length(len(costs)),
        has_entries(
            {key: close_to(cost, COST_TOLERANCE) for key, cost in costs.items()}
        ),
    )


@pytest.mark.cli_analytics
@pytest.mark.api
def test_session_list_and_detail_show_the_same_cost(
    analytics_utils, filters, mixed_sessions, expected_costs
):
    """The session list and each session's own page show the cost of the prices that
    apply to that session."""
    expected = {
        seed.session_id: expected_costs[key] for key, seed in mixed_sessions.items()
    }

    sessions = analytics_utils.get_cli_analytics_sessions(**filters).data.sessions
    details = [
        analytics_utils.find_cli_analytics_session(session_id)
        for session_id in expected
    ]

    assert_that({row.trace_id: row.cost_usd for row in sessions}, _exactly(expected))
    assert_that({row.trace_id: row.cost_usd for row in details}, _exactly(expected))


@pytest.mark.cli_analytics
@pytest.mark.api
def test_total_cost_is_the_sum_of_the_session_costs(
    analytics_utils, filters, mixed_sessions, expected_costs
):
    """The project's total counts every session and adds up their costs."""
    kpis = analytics_utils.get_cli_analytics_cost(**filters).data.kpis

    assert_that(kpis.total_sessions, equal_to(len(mixed_sessions)))
    assert_that(
        kpis.total_cost_usd, close_to(sum(expected_costs.values()), COST_TOLERANCE)
    )


@pytest.mark.cli_analytics
@pytest.mark.api
def test_user_costs_are_the_sums_of_their_session_costs(
    analytics_utils, filters, cli_analytics_users, expected_costs
):
    """The cost breakdown and the user list both show each user the cost of their own
    sessions."""
    expected = {
        cli_analytics_users[OWNER].email: expected_costs[CLI_PRICED],
        cli_analytics_users[MEMBER].email: expected_costs[CATALOG_PRICED],
    }

    by_user = analytics_utils.get_cli_analytics_cost(**filters).data.cost_by_user
    users = analytics_utils.get_cli_analytics_users(**filters).data.rows

    assert_that(
        {row.developer_name: row.cost_usd for row in by_user}, _exactly(expected)
    )
    assert_that({row.developer_name: row.cost_usd for row in users}, _exactly(expected))


@pytest.mark.cli_analytics
@pytest.mark.api
def test_only_the_unpriced_session_makes_the_cost_incomplete(
    analytics_utils, filters, mixed_sessions
):
    """The total is marked incomplete and names the model without a price, and only that
    model's session lists it."""
    unpriced_model = mixed_sessions[UNPRICED].model

    total = analytics_utils.get_cli_cost_unpriced_models(**filters)
    by_session = {
        key: analytics_utils.get_cli_session_unpriced_models(seed.session_id)
        for key, seed in mixed_sessions.items()
    }

    assert_that(total, equal_to((True, [unpriced_model])))
    assert_that(
        by_session,
        equal_to({CLI_PRICED: [], CATALOG_PRICED: [], UNPRICED: [unpriced_model]}),
    )
