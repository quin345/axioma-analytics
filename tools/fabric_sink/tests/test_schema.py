import pyarrow as pa
import pytest

from tools.fabric_sink.schema import (Col, arrow_schema, check_ident, create_schemas_sql, create_table_sql,
                                      qident, text_type)


def test_type_mapping():
    assert Col("ts", "TIMESTAMP").sql_type() == "datetime2(6)"
    assert Col("p", "DOUBLE").sql_type() == "float"
    assert Col("n", "LONG").sql_type() == "bigint"
    assert Col("l", "INT").sql_type() == "int"
    assert Col("f", "BOOLEAN").sql_type() == "bit"
    assert Col("s", "SYMBOL", 5).sql_type() == "varchar(32)"
    assert Col("s", "STRING", 5, unicode=True).sql_type() == "nvarchar(256)"   # 128-char floor for non-SYMBOL text
    assert Col("s", "SHORT").sql_type() == "smallint"


def test_arrow_types():
    sch = arrow_schema([Col("ts", "TIMESTAMP"), Col("b", "BOOLEAN"), Col("s", "SYMBOL", 3), Col("l", "LONG"),
                        Col("i", "INT"), Col("d", "DOUBLE")])
    assert sch.field("ts").type == pa.timestamp("us", tz="UTC")
    assert sch.field("b").type == pa.bool_() and sch.field("s").type == pa.string()
    assert sch.field("l").type == pa.int64() and sch.field("i").type == pa.int32()


def test_text_sizing_has_headroom():
    assert text_type(0) == "varchar(32)"
    assert text_type(16) == "varchar(32)"
    assert text_type(17) == "varchar(64)"
    assert text_type(300) == "varchar(1024)"
    assert text_type(2000) == "varchar(4000)"
    assert text_type(2001) == "varchar(max)"
    assert text_type(2001, unicode=True) == "nvarchar(max)"


def test_ddl_pk_rowstore_and_heap_never_columnstore():
    cols = [Col("ts", "TIMESTAMP"), Col("rows", "LONG"), Col("sym", "SYMBOL", 6)]
    pk = create_table_sql("market", "ct_tick", cols, ("ts", "sym"))
    assert "[ts] datetime2(6) NOT NULL" in pk and "[sym] varchar(32) NOT NULL" in pk and "[rows] bigint," in pk
    assert "CONSTRAINT [pk_ct_tick] PRIMARY KEY CLUSTERED ([ts], [sym]) WITH (IGNORE_DUP_KEY = ON)" in pk
    assert pk.rstrip().endswith("WITH (DATA_COMPRESSION = PAGE)") and "COLUMNSTORE" not in pk.upper()
    assert pk.startswith("IF OBJECT_ID(N'market.ct_tick', N'U') IS NULL")
    staging = create_table_sql("market", "ct_tick__pk", cols, ("ts",), "pk_ct_tick__pk")
    assert "[pk_ct_tick__pk]" in staging
    hp = create_table_sql("market", "bn_collector_event", cols, None)
    assert "PRIMARY KEY" not in hp and "INDEX" not in hp and "DATA_COMPRESSION = PAGE" in hp
    with pytest.raises(ValueError):
        create_table_sql("market", "t", cols, ("nope",))


def test_identifier_safety():
    assert qident("a]b") == "[a]]b]"
    with pytest.raises(ValueError):
        check_ident("x; DROP TABLE y")
    with pytest.raises(ValueError):
        create_table_sql("market", "t; drop", [Col("a", "LONG")], None)


def test_schemas_use_dbo_authorization():
    sql = create_schemas_sql()
    assert [s.split("CREATE SCHEMA ")[1].split()[0] for s in sql] == ["market", "trading", "bars", "archive", "meta"]
    assert all("AUTHORIZATION dbo" in s for s in sql)
