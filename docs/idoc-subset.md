# The IDoc subset, and where each fact comes from

The parser covers what is on this page and nothing else. It is not a general IDoc library.

**How the facts were checked.** Every table below was compared with pages that were opened while this was written. SAP's own pages on the subject ([Delivery Interface](https://help.sap.com/docs/SAP_S4HANA_ON-PREMISE/c7894a248ca14f74aca67f97528e5ad7/0eedbf53f106b44ce10000000a174cb4.html), [IDoc status values](https://help.sap.com/docs/SUPPORT_CONTENT/abap/3353525129.html)) do not allow automated access and **were not read**; the links are here for you. What was read instead are public copies of the data dictionary, the interface descriptions of companies that exchange these IDocs, and, for the IDoc adapter, SAP's documentation on GitHub. Where two independent sources were found, both are named. Nothing was compared with a real system.

## Which IDocs

| | Message type | Basic type | Direction (`DIRECT`) | Read from |
|---|---|---|---|---|
| Delivery to the warehouse | `SHPORD` | `DELVRY03` | 1, out of the ERP | [TraceLink, warehouse shipping order](https://www.tracelink.com/resources/tracelink-university/warehouse-shipping-order-idoc) |
| Goods issue confirmed | `SHPCON` | `DELVRY03` | 2, into the ERP | [TraceLink, warehouse shipping advice](https://www.tracelink.com/resources/tracelink-university/warehouse-shipping-advice-idoc) (with `DELVRY07`), [stoolkit](https://stoolkit.blogspot.com/2020/08/delivery-interfaces.html) |
| Stock correction | `MBGMCR` | `MBGMCR03` | 2, into the ERP | [nocin.eu](https://nocin.eu/abap-idoc-mbgmcr-goods-movement/), [sap4tech](https://sap4tech.net/sap-good-movement-idoc/) |

`SHPORD` and `SHPCON` are the pair for a warehouse run by somebody else. `WHSORD` and `WHSCON`, for a warehouse system of one's own, are described as functionally identical (stoolkit). The values of `DIRECT` are in the [dictionary](https://www.sapdatasheet.org/abap/doma/edi_direct.html).

## Records

- **Control record `EDI_DC40`**, 36 fields, 524 characters. Lengths from the [dictionary](https://www.sapdatasheet.org/abap/tabl/edi_dc40.html), offsets from the [interface description of the University Hospital Basel](https://www.unispital-basel.ch/dam/jcr:8cfdfeb4-ca36-41ba-91d3-1465a7897db4/Anleitung_SAP_IDoc_EN.PDF). A test compares all 36.
- **Data record `EDI_DD40`**, 63 characters of header and up to 1,000 of data. Same two sources ([dictionary](https://www.sapdatasheet.org/abap/tabl/edi_dd40.html)).
- **Status record `EDI_DS40`**, 24 fields, 562 characters: [dictionary](https://www.sapdatasheet.org/abap/tabl/edi_ds40.html).
- **XML**: `<DELVRY03><IDOC BEGIN="1"><EDI_DC40 SEGMENT="1">`, child segments inside their parents, as in [TraceLink's example](https://opus.tracelink.com/documentation/2025.4/en-US/api/prod-delivery-tracking/shipment_notification/shipment_notification_idoc_delvry03-example.htm).

## Segments

The tree is from [se80.co.uk, DELVRY03](https://www.se80.co.uk/sap-idocs/?name=delvry03) and [MBGMCR03](https://www.se80.co.uk/sap-idocs/?name=mbgmcr03). Fields and lengths are from the dictionary pages linked in the table; for the delivery segments, se80.co.uk gives the same lengths.

| Segment | Fields used | In a flat file |
|---|---|---|
| [`E1EDL20`](https://www.sapdatasheet.org/abap/tabl/e1edl20.html) header, one per IDoc | `VBELN` `VSTEL` `LGNUM` | `E2EDL20004` |
| [`E1EDL18`](https://www.sapdatasheet.org/abap/tabl/e1edl18.html) control | `QUALF` | `E2EDL18` |
| [`E1ADRM1`](https://www.sapdatasheet.org/abap/tabl/e1adrm1.html) partner | `PARTNER_Q` = `WE`: `PARTNER_ID` `NAME1` `STREET1` `POSTL_COD1` `CITY1` `COUNTRY1` | `E2ADRM1001` |
| [`E1EDT13`](https://www.sapdatasheet.org/abap/tabl/e1edt13.html) dates | `QUALF` = `006`: `NTANF` planned, `ISDD` `ISDZ` actual | `E2EDT13001`, `E2EDT13` |
| [`E1EDL24`](https://www.sapdatasheet.org/abap/tabl/e1edl24.html) item | `POSNR` `MATNR` `ARKTX` `WERKS` `LGORT` `CHARG` `LFIMG` `VRKME` `LGMNG` `MEINS` `HIPOS` | `E2EDL24007` |
| [`E1EDL19`](https://www.sapdatasheet.org/abap/tabl/e1edl19.html) item control | `QUALF` | `E2EDL19` |
| [`E1MBGMCR`](https://www.sapdatasheet.org/abap/tabl/e1mbgmcr.html) | (root) | not confirmed, XML only |
| [`E1BP2017_GM_HEAD_01`](https://www.sapdatasheet.org/abap/tabl/e1bp2017_gm_head_01.html) | `PSTNG_DATE` `DOC_DATE` `REF_DOC_NO` | not confirmed |
| [`E1BP2017_GM_CODE`](https://www.sapdatasheet.org/abap/tabl/e1bp2017_gm_code.html) | `GM_CODE` | not confirmed |
| [`E1BP2017_GM_ITEM_CREATE`](https://www.sapdatasheet.org/abap/tabl/e1bp2017_gm_item_create.html) | `MATERIAL` `PLANT` `STGE_LOC` `BATCH` `MOVE_TYPE` `ENTRY_QNT` `ENTRY_UOM_ISO` | not confirmed |

**Why the version in a flat file matters.** A flat file names segment *definitions*. The unnumbered [`E2EDL20`](https://www.sapdatasheet.org/abap/tabl/e2edl20.html) has weight fields of 18 characters where the current layout has 17 and 15, so everything behind them moves by several characters. [edinode](https://edinode.com/edi-dictionary/sap-idoc-shpmnt05) gives offsets for `E2EDL20004`, `E2EDL24007`, `E2EDT13001` and `E2ADRM1001` that were calibrated against real files, and for the fields used here they fit the lengths above. Any other version of a segment that matters is refused with a message. Adding one takes its layout and one line in `idoc_bridge/idoc/layout.py`.

Segments and fields outside the subset are not read, and the history of the message lists them.

## Values

- `E1EDL18-QUALF`: `ORI` original, `CHA` change (outbound), `DEL` delete, `PGI` post goods issue (inbound). [Dictionary](https://www.sapdatasheet.org/abap/doma/edi_vtdl18.html), [leanx](https://leanx.eu/en/sap/table/e1edl18.html).
- `E1EDL19-QUALF`: `QUA` change quantity. [Dictionary](https://www.sapdatasheet.org/abap/doma/edi_vtdl19.html).
- `E1EDT13-QUALF`: `006` goods issue. [Dictionary](https://www.sapdatasheet.org/abap/doma/edi_vtdt13.html).
- `GM_CODE` `04` is a transfer posting: [matse.dev](https://matse.dev/programming/sap/2022/07/11/sap-bapi-goodsmvt-create.html), nocin.eu.
- Movement types `344` unrestricted to blocked, `343` back: [erpgreat](https://www.erpgreat.com/materials/344-343-movement-unrestricted-to-blocked-stocks.htm), [bhagwatbhokare](https://bhagwatbhokare.com/2026/11/16/sap-mm-movement-types/). A [third page](https://mohanranga.squarespace.com/blogs/movement-types) describes 344 differently; the two that agree were followed. Both are entries in the value mapping, not code.

## Status values

The meaning of each number is from [sapintegrationhub](https://sapintegrationhub.com/sap-s4-hana/sap-idoc-status-codes-guide/), [Munich Enterprise](https://www.munich-enterprise.com/en/sap-idoc-status), [ecosio](https://ecosio.com/en/blog/idoc-status-in-sap-erp/) and [purchaseorders.io](https://purchaseorders.io/blog/sap-idoc-tables-status-codes), which agree. 04 to 17 belong to the external subsystem ([overview](https://chpnmurthy.wordpress.com/2018/01/12/idoc-status-codes/)), and that is the role of this bridge.

| Status | Meaning | Set here by |
|---|---|---|
| 01, 02, 03 | IDoc generated; error passing data to port; data passed to port OK | the ERP stand-in |
| 05 | Error during translation | the bridge, when a value has no mapping |
| 06 | Translation OK | the bridge, in its own history only |
| 11 | Error during dispatch | the bridge, when it gives up |
| 12 | Dispatch OK | the bridge, when the warehouse has the order |
| 17 | Functional acknowledgement negative | the bridge, when the warehouse refuses the order |
| 50, 64, 53, 51 | IDoc added; ready to be transferred to the application; application document posted; not posted | the ERP stand-in, for incoming IDocs |

05, 11, 12 and 17 go to the ERP as `EDI_DS40` records. For "replaced by a newer message" no status fits, so none is sent: the IDoc stays at 03 in the ERP, and the monitor says why.

## Left out, because it could not be confirmed

- How `HLEVEL` is counted. The field stays empty when writing and is not looked at when reading.
- Names of the `MBGMCR03` segments in a flat file.
- What `SERIAL` holds. Messages are put in order by `CREDAT`, `CRETIM`, then `DOCNUM`.
- Whether a posting program accepts `ENTRY_UOM_ISO` without `ENTRY_UOM`.
- That `CHA` carries the complete delivery. **The bridge assumes it does**, and refuses a change without items.

## Left out, because it is more than this needs

Handling units (`E1EDL37`, `E1EDL44`), batch splits, serial numbers, texts, export and dangerous goods data, `DELVRY07` and its long material number, customer extensions, several deliveries in one IDoc. A batch split is recognised by `HIPOS` or a quantity of 0 and waits for a person.
