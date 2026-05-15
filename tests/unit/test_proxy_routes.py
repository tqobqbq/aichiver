from unittest.mock import MagicMock

from webarchiver.api.routes_proxies import create_proxy, delete_proxy, list_proxies


def test_proxy_routes_exist() -> None:
    assert callable(list_proxies)
    assert callable(create_proxy)
    assert callable(delete_proxy)


def test_list_proxies_returns_active_rows_with_masked_url() -> None:
    row = type(
        "ProxyRow",
        (),
        {
            "id": 7,
            "label": "Rotating EU",
            "proxy_url": "http://user:secret@proxy.example:8080",
            "is_active": True,
            "created_at": None,
        },
    )()
    db = MagicMock()
    db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [row]

    result = list_proxies(db=db)

    assert result == {
        "items": [
            {
                "id": 7,
                "label": "Rotating EU",
                "proxy_url_masked": "http://user:***@proxy.example:8080",
                "is_active": True,
                "created_at": None,
            }
        ]
    }


def test_create_proxy_persists_label_and_url() -> None:
    db = MagicMock()

    result = create_proxy({"label": "US Pool", "proxy_url": "http://proxy.local:8080"}, db=db)

    added = db.add.call_args.args[0]
    assert added.label == "US Pool"
    assert added.proxy_url == "http://proxy.local:8080"
    assert added.is_active is True
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(added)
    assert result["label"] == "US Pool"
    assert result["proxy_url_masked"] == "http://proxy.local:8080"


def test_delete_proxy_soft_deletes_row() -> None:
    row = type("ProxyRow", (), {"is_active": True, "is_deleted": False})()
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = row

    result = delete_proxy(3, db=db)

    assert result == {"status": "deleted", "id": 3}
    assert row.is_active is False
    assert row.is_deleted is True
    db.commit.assert_called_once()
