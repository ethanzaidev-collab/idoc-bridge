"""The IDoc subset this bridge reads and writes: record layouts, segments, fields and their lengths.

Everything in this file was looked up in public documentation. docs/idoc-subset.md names the page for every table and
says what was left out because it could not be confirmed. Fields that are listed but not read are here for one reason:
in a flat file a field is found by its offset, and the offset is the sum of the lengths before it.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Field:
    name: str
    length: int


def fields(text: str) -> tuple[Field, ...]:
    """'VBELN 10, VSTEL 4' as fields."""
    pairs = (part.split() for part in text.split(","))
    return tuple(Field(name, int(length)) for name, length in pairs)


def width(layout: tuple[Field, ...]) -> int:
    return sum(field.length for field in layout)


# The control record, EDI_DC40: 524 characters.
CONTROL = fields(
    "TABNAM 10, MANDT 3, DOCNUM 16, DOCREL 4, STATUS 2, DIRECT 1, OUTMOD 1, EXPRSS 1, TEST 1, IDOCTYP 30, CIMTYP 30, "
    "MESTYP 30, MESCOD 3, MESFCT 3, STD 1, STDVRS 6, STDMES 6, SNDPOR 10, SNDPRT 2, SNDPFC 2, SNDPRN 10, SNDSAD 21, "
    "SNDLAD 70, RCVPOR 10, RCVPRT 2, RCVPFC 2, RCVPRN 10, RCVSAD 21, RCVLAD 70, CREDAT 8, CRETIM 6, REFINT 14, "
    "REFGRP 14, REFMES 14, ARCKEY 70, SERIAL 20"
)
CONTROL_NAME = "EDI_DC40"

# The data record, EDI_DD40: 63 characters of header and up to 1,000 of application data.
DATA_HEADER = fields("SEGNAM 30, MANDT 3, DOCNUM 16, SEGNUM 6, PSGNUM 6, HLEVEL 2")
SDATA_LENGTH = 1000

# The status record, EDI_DS40.
STATUS = fields(
    "TABNAM 10, MANDT 3, DOCNUM 16, LOGDAT 8, LOGTIM 6, STATUS 2, STAMQU 3, STAMID 20, STAMNO 3, STATYP 1, STAPA1 50, "
    "STAPA2 50, STAPA3 50, STAPA4 50, STATXT 70, UNAME 12, REPID 30, ROUTID 30, SEGNUM 6, SEGFLD 30, REFINT 14, "
    "REFGRP 14, REFMES 14, ARCKEY 70"
)
STATUS_NAME = "EDI_DS40"


@dataclass(frozen=True)
class SegmentType:
    name: str
    parent: str | None
    fields: tuple[Field, ...]  # from the first one up to the last one that is used here
    used: frozenset[str]
    definitions: tuple[str, ...] = ()  # names in a flat file whose layout was confirmed; the first one is written
    most: int = 99_999  # how often it may occur under its parent


def segment(
    name: str, parent: str | None, layout: str, used: str, definitions: str = "", most: int = 99_999
) -> SegmentType:
    kind = SegmentType(name, parent, fields(layout), frozenset(used.split()), tuple(definitions.split()), most)
    unknown = kind.used - {field.name for field in kind.fields}
    if unknown:
        raise ValueError(f"{name} uses fields that are not in its layout: {sorted(unknown)}")
    return kind


# DELVRY03, the delivery. A bridge message holds one delivery, so one E1EDL20 per IDoc.
DELIVERY = {
    kind.name: kind
    for kind in (
        segment(
            "E1EDL20",
            None,
            "VBELN 10, VSTEL 4, VKORG 4, LSTEL 2, VKBUR 4, LGNUM 3",
            "VBELN VSTEL LGNUM",
            "E2EDL20004",
            most=1,
        ),
        segment("E1EDL18", "E1EDL20", "QUALF 3, PARAM 20", "QUALF", "E2EDL18", most=99),
        segment(
            "E1ADRM1",
            "E1EDL20",
            "PARTNER_Q 3, ADDRESS_T 1, PARTNER_ID 17, JURISDIC 17, LANGUAGE 2, FORMOFADDR 15, NAME1 40, NAME2 40, "
            "NAME3 40, NAME4 40, NAME_TEXT 50, NAME_CO 40, LOCATION 40, BUILDING 10, FLOOR 10, ROOM 10, STREET1 40, "
            "STREET2 40, STREET3 40, HOUSE_SUPL 4, HOUSE_RANG 10, POSTL_COD1 10, POSTL_COD3 10, POSTL_AREA 15, "
            "CITY1 40, CITY2 40, POSTL_PBOX 10, POSTL_COD2 10, POSTL_CITY 40, TELEPHONE1 30, TELEPHONE2 30, "
            "TELEFAX 30, TELEX 30, E_MAIL 70, COUNTRY1 3",
            "PARTNER_Q PARTNER_ID NAME1 STREET1 POSTL_COD1 CITY1 COUNTRY1",
            "E2ADRM1001",
            most=99,
        ),
        segment(
            "E1EDT13",
            "E1EDL20",
            "QUALF 3, VSTZW 4, VSTZW_BEZ 20, NTANF 8, NTANZ 6, NTEND 8, NTENZ 6, TZONE_BEG 6, ISDD 8, ISDZ 6",
            "QUALF NTANF ISDD ISDZ",
            "E2EDT13001 E2EDT13",
            most=99,
        ),
        segment(
            "E1EDL24",
            "E1EDL20",
            "POSNR 6, MATNR 18, MATWA 18, ARKTX 40, ORKTX 40, SUGRD 4, SUDRU 1, MATKL 9, WERKS 4, LGORT 4, CHARG 10, "
            "KDMAT 22, LFIMG 15, VRKME 3, LGMNG 15, MEINS 3, NTGEW 15, BRGEW 15, GEWEI 3, VOLUM 15, VOLEH 3, "
            "LGPBE 10, HIPOS 6",
            "POSNR MATNR ARKTX WERKS LGORT CHARG LFIMG VRKME LGMNG MEINS HIPOS",
            "E2EDL24007",
        ),
        segment("E1EDL19", "E1EDL24", "QUALF 3, PARAM 20", "QUALF", "E2EDL19", most=99),
    )
}

# MBGMCR03, a goods movement. The names of these segments in a flat file could not be confirmed, so it is XML only.
GOODS_MOVEMENT = {
    kind.name: kind
    for kind in (
        segment("E1MBGMCR", None, "TESTRUN 1", "TESTRUN", most=1),
        segment(
            "E1BP2017_GM_HEAD_01",
            "E1MBGMCR",
            "PSTNG_DATE 8, DOC_DATE 8, REF_DOC_NO 16",
            "PSTNG_DATE DOC_DATE REF_DOC_NO",
            most=1,
        ),
        segment("E1BP2017_GM_CODE", "E1MBGMCR", "GM_CODE 2", "GM_CODE", most=1),
        segment(
            "E1BP2017_GM_ITEM_CREATE",
            "E1MBGMCR",
            "MATERIAL 18, PLANT 4, STGE_LOC 4, BATCH 10, MOVE_TYPE 3, STCK_TYPE 1, SPEC_STOCK 1, VENDOR 10, "
            "CUSTOMER 10, SALES_ORD 10, S_ORD_ITEM 6, SCHED_LINE 4, VAL_TYPE 10, ENTRY_QNT 15, ENTRY_UOM 3, "
            "ENTRY_UOM_ISO 3",
            "MATERIAL PLANT STGE_LOC BATCH MOVE_TYPE ENTRY_QNT ENTRY_UOM_ISO",
        ),
    )
}

BASIC_TYPES: dict[str, dict[str, SegmentType]] = {"DELVRY03": DELIVERY, "MBGMCR03": GOODS_MOVEMENT}

# Message type, basic type and direction as the ERP sees it (1 outbound, 2 inbound).
SHIPPING_ORDER = ("SHPORD", "DELVRY03", "1")
SHIPPING_CONFIRMATION = ("SHPCON", "DELVRY03", "2")
GOODS_MOVEMENT_POSTING = ("MBGMCR", "MBGMCR03", "2")

# E1EDL18-QUALF on the way out, and on the way in.
ORIGINAL, CHANGE, DELETE = "ORI", "CHA", "DEL"
POST_GOODS_ISSUE = "PGI"
# E1EDL19-QUALF: the quantity of the item is changed to the one in LFIMG.
CHANGE_QUANTITY = "QUA"
# E1EDT13-QUALF
GOODS_ISSUE_DATE = "006"
# E1ADRM1-PARTNER_Q
SHIP_TO = "WE"

# The status values used here, with the meaning the ERP gives them. The list is longer; docs/idoc-subset.md has the
# source and says who sets which.
STATUS_TEXT = {
    "01": "IDoc generated",
    "02": "Error passing data to port",
    "03": "Data passed to port OK",
    "05": "Error during translation",
    "06": "Translation OK",
    "11": "Error during dispatch",
    "12": "Dispatch OK",
    "17": "Functional acknowledgement negative",
    "50": "IDoc added",
    "51": "Application document not posted",
    "53": "Application document posted",
    "56": "IDoc with errors added",
    "64": "IDoc ready to be transferred to application",
}
