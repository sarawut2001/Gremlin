# Gremlin MVP — Reviewed Implementation Plan

เอกสารนี้ทบทวนแผนการดำเนินงาน **Phase 1–8** ตั้งแต่เริ่มจนจบเทียบกับไฟล์จริงใน `/Users/bic-sarawut/Project/Gremlin` โดยแยกชัดเจนระหว่าง:
- **สถานะ MVP ปัจจุบัน:** ส่วนที่สร้างเสร็จและผ่าน Verification แล้ว (Python `3.9.6`, Node `v22.17.1`, `unittest` 7/7, `node --test` 5/5, E2E 116 requests / 6 root-cause clusters)
- **ข้อค้นพบจากการทบทวนโค้ดจริง (Review Findings):** ช่องโหว่ย่อย ข้อจำกัด และจุดที่ผูกกับโดเมน demo ที่พบเมื่อตรวจโค้ดทีละบรรทัด
- **แผน Hardening รอบถัดไป:** งานปรับปรุงที่มีการจัดลำดับความสำคัญ (`P0` / `P1` / `P2`) และเกณฑ์การผ่านงาน (Acceptance Criteria) ของแต่ละ Phase

> หมายเหตุ: รายการ **P0 + P1 (`3.1`–`3.6`) และ P2 Backlog ทั้งหมด** ดำเนินการแก้ไขและผ่าน Verification ครบแล้ว (`Python 3.9.6`, `Node v22.17.1`, `unittest` 10/10, `node --test` 11/11, `--dry-run` estimate `116` ตรงกับ E2E `116` requests, `--fail-on-anomaly critical` exit code `2`)

---

## 1. ภาพรวมสถาปัตยกรรมและ Data Pipeline

```mermaid
flowchart LR
  S["OpenAPI 3.x (YAML/JSON)"] --> P["scripts/parse_schema.py"]
  P --> SPEC["Normalized Spec + validBaseline"]
  SPEC --> G["scripts/generate_payloads.py --seed 42"]
  G --> PAY["payloads.json (baselines, cases, race_plans)"]
  PAY --> R["scripts/runner.mjs (Guardrails + Burst Pool)"]
  API["Target / demo/server.mjs"] <--> R
  R --> RES["results.json (anomaly + rootCauseClusters)"]
  RES --> T["SKILL.md + report-template.md"]
  T --> REP["Actionable Bug Report + Redacted curl"]
```

### หลักการที่ต้องรักษาไว้ทุก Phase
- **Zero External Runtime Dependencies:** Python 3.9+ stdlib (รองรับ `PyYAML` แบบ optional เท่านั้น), Node 18+ built-ins เท่านั้น
- **Hybrid Design:** งานที่ต้องการความแม่นยำและทำซ้ำได้อยู่ใน scripts; งาน scoping, consent, false-positive triage และสรุปรายงานอยู่ใน `SKILL.md` และ `references/`
- **Safety-First Guardrails:** Loopback-only เป็นค่าเริ่มต้น, `--allow-host` เฉพาะเมื่อได้รับอนุญาต, Hard cap (`--max-requests`, `--concurrency`, `--timeout-ms`), ปิด redirect, circuit breaker `429`/`503`, และ redact sensitive headers โดยไม่บัง `Idempotency-Key`
- **Target Directory Rule:** เก็บไฟล์ทั้งหมดไว้ภายใต้ `/Users/bic-sarawut/Project/Gremlin` โดยไม่สร้างโฟลเดอร์ `/gremlin` ซ้อน

---

## 2. สรุปสถานะและแผนการทบทวนราย Phase (Phase 1–8)

### Phase 1: Inspect Workspace & Verify Runtimes
- **เป้าหมาย:** ตรวจสภาพแวดล้อมจริงก่อนเขียนโค้ดเพื่อป้องกัน version/path mismatch
- **สถานะ MVP:** เสร็จสมบูรณ์
  - Workspace จริง: `/Users/bic-sarawut/Project/Gremlin`
  - Runtime ที่ยืนยันแล้ว: `Python 3.9.6`, `Node v22.17.1`, ไม่มี `PyYAML` (`ModuleNotFoundError`)
- **ข้อค้นพบจากการทบทวน:**
  - ไม่มีข้อผิดพลาดในขั้นนี้ แต่ควรเพิ่มคำสั่งตรวจ Python/Node ขั้นต่ำและตรวจ `git status` (หากเปลี่ยนเป็น git repo) ในขั้นตอน pre-flight ของเอกสาร
- **งานปรับปรุงที่แนะนำ:**
  - รักษาข้อกำหนด `Python 3.9+` และ `Node 18+` ในโค้ดและเอกสารทุกไฟล์ (ห้ามใช้ syntax เฉพาะ Python 3.10+ เช่น `match/case` หรือ `isinstance(x, A | B)`)
- **Acceptance Criteria:**
  - สคริปต์ Python รันผ่านบน `Python 3.9.6` โดยไม่พึ่ง `PyYAML`
  - สคริปต์ Node รันผ่านบน `Node 18+` โดยไม่มี `package.json` / `node_modules`

---

### Phase 2: OpenAPI Spec & Local Demo Server
- **เป้าหมาย:** สร้างสเปค API ตัวอย่างที่สมจริงและเซิร์ฟเวอร์จำลองที่มีบั๊กตั้งใจ 3 กลุ่มชัดเจนเพื่อใช้พิสูจน์ pipeline
- **ไฟล์ที่เกี่ยวข้อง:**
  - [orders-openapi.yaml](/Users/bic-sarawut/Project/Gremlin/examples/orders-openapi.yaml)
  - [server.mjs](/Users/bic-sarawut/Project/Gremlin/demo/server.mjs)
- **สถานะ MVP:** เสร็จสมบูรณ์และใช้งานใน E2E verification ได้แล้ว
- **ข้อค้นพบจากการทบทวนโค้ดจริง:**
  1. **`items[].unit_price` precision check ยังปล่อยผ่าน `0.30000000000000004` (`P1`):**
     - ที่ [server.mjs:122](/Users/bic-sarawut/Project/Gremlin/demo/server.mjs#L122) ใช้ `Math.abs(Math.round(item.unit_price * 100) - item.unit_price * 100) > 1e-9`
     - ค่า `0.30000000000000004 * 100` เท่ากับ `30.000000000000004` ซึ่งต่างจาก `30` อยู่ `3.55e-15` (น้อยกว่า `1e-9`) จึงหลุดเป็น `201` และถูกจัดรวมกับบั๊ก `amount` ทั้งที่ตั้งใจให้ validate เฉพาะ `amount` เป็น Bug 2
  2. **`decodeURIComponent` ยังไม่ดัก `URIError` (`P2`):**
     - ที่ [server.mjs:256](/Users/bic-sarawut/Project/Gremlin/demo/server.mjs#L256) และ [server.mjs:268](/Users/bic-sarawut/Project/Gremlin/demo/server.mjs#L268) หาก client ส่ง percent-encoding เสีย (เช่น `/orders/%E0%A4%A`) จะโยน `URIError` ออกเป็น `500` แทน `400`
  3. **การเปลี่ยนแปลง state ของ `ord_1`:**
     - Baseline check ของ `POST /orders/ord_1/pay` ทำให้ `ord_1` เปลี่ยนเป็น `paid` ทันที ส่งผลให้ mutation cases ถัดไปที่ผ่าน shape validation จะได้ `409` แทนที่จะลงลึกถึงตรรกะภายใน (บันทึกไว้ใน `SKILL.md` แล้ว แต่ควรระบุไว้เป็นพฤติกรรมที่คาดหมายของ demo ด้วย)
  4. **`POST /orders/:id/pay` ไม่บังคับ `maximum: 1000000`:**
     - สเปคกำหนด `maximum: 1000000` แต่ handler ตรวจแค่ `body.amount > 0`
- **งานปรับปรุงที่แนะนำ:**
  - เปลี่ยนการตรวจทศนิยม 2 ตำแหน่งของ `items[].unit_price` ให้ตรวจจากสตริง/Decimal-safe check (หรือ `raw` JSON token) แทน tolerance `1e-9`
  - ครอบ `decodeURIComponent` ด้วย helper `safeDecodePathParam()` ที่คืน `400` เมื่อเกิด `URIError`
  - เพิ่มการตรวจ `body.amount <= 1000000` และ `multipleOf: 0.01` ใน `POST /orders/:id/pay` (เก็บ Bug 2 ไว้เฉพาะ `POST /orders` `amount` เพื่อไม่ให้ signal ปนกัน)
- **Acceptance Criteria:**
  - E2E run กับ demo server รายงานเฉพาะ 3 กลุ่มบั๊กที่ตั้งใจไว้ (`customer_name` `\u202e`/`\u0000`, `amount` บน `POST /orders`, และ race/idempotency บน `/orders` + `/orders/{id}/pay`)
  - Malformed URL percent-encoding ได้ `400` ไม่ใช่ `500`

---

### Phase 3: OpenAPI Schema Parser & Pure-Python YAML Fallback
- **เป้าหมาย:** แปลง OpenAPI 3.x JSON/YAML ให้เป็น normalized spec พร้อม `validBaseline` โดยทำงานได้แม้ไม่มี `PyYAML`
- **ไฟล์ที่เกี่ยวข้อง:** [parse_schema.py](/Users/bic-sarawut/Project/Gremlin/scripts/parse_schema.py)
- **สถานะ MVP:** เสร็จสมบูรณ์ (ทดสอบ `yaml_subset_fallback` ผ่านแล้ว)
- **ข้อค้นพบจากการทบทวนโค้ดจริง:**
  1. **`synthesize_baseline_value` ไม่ clamp `number` ตาม `maximum` (`P1`):**
     - ที่ [parse_schema.py:760](/Users/bic-sarawut/Project/Gremlin/scripts/parse_schema.py#L760) และ [parse_schema.py:809](/Users/bic-sarawut/Project/Gremlin/scripts/parse_schema.py#L809) เมื่อชื่อฟิลด์มีคำว่า `price`, `amount`, หรือ `total` จะตั้งค่าเริ่มต้นเป็น `49.95` และตรวจแค่ `minimum`/`multipleOf` แต่ **ไม่ตรวจ `maximum`** (หาก schema กำหนด `maximum: 10` baseline จะไม่ valid ตั้งแต่เริ่ม)
  2. **Nested block sequence (`- - item`) ยังไม่รองรับใน YAML subset parser (`P2`):**
     - ที่ [parse_schema.py:433](/Users/bic-sarawut/Project/Gremlin/scripts/parse_schema.py#L433) และ [parse_schema.py:452](/Users/bic-sarawut/Project/Gremlin/scripts/parse_schema.py#L452) เมื่อ `after_dash` ขึ้นต้นด้วย `- ` จะไม่เรียก `_parse_sequence` ซ้อน แต่ตกไป `_parse_value` และคืน string `"- ..."`
  3. **ฟีเจอร์ OpenAPI ที่ยังไม่ได้ดึงออกมา (`P2`):**
     - ยังไม่รองรับ `requestBody` ที่เป็น top-level `array`, `pattern`, `additionalProperties`, `discriminator`, และ `exclusiveMinimum`/`exclusiveMaximum` แบบตัวเลข (OpenAPI 3.1)
  4. **การจัดกลุ่ม `semanticTags`:**
     - `lowered = field_name.lower()` ยังไม่ครอบคลุมคำเช่น `total_cents`, `unitCost` (กรณี substring ทำงานได้สำหรับ `cost` แต่ token split ไม่แยก camelCase เช่น `createdAt` ซึ่งรอดเพราะ `format: date-time` หรือ `endswith("_at")` — หากเป็น `updatedAt` ที่ไม่มี `format` อาจพลาดแท็ก `temporal`)
- **งานปรับปรุงที่แนะนำ:**
  - เพิ่มการ clamp `val` ด้วย `maximum` และรองรับ `exclusiveMinimum`/`exclusiveMaximum` ใน `synthesize_baseline_value`
  - เพิ่ม guard/support สำหรับ nested sequence (`- - `) ใน `_parse_sequence` (หรือ fail loudly ด้วย `YamlSubsetError` ถ้าไม่รองรับ)
  - รองรับ camelCase tokenization ใน `infer_semantic_tags` (`re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", field_name)`)
  - บันทึก metadata เพิ่มเติม เช่น `pattern` และ `maxItems`/`minItems` ใน field descriptors
- **Acceptance Criteria:**
  - `load_openapi_document` อ่าน `examples/orders-openapi.yaml` ได้ผลลัพธ์ตรงกันทั้งเมื่อมีและไม่มี `PyYAML`
  - ฟิลด์การเงินที่มี `maximum: 10` สร้าง baseline ที่ `<= 10`
  - Anchors/aliases/tabs/complex keys ยังคง fail loudly ด้วย `YamlSubsetError`

---

### Phase 4: Deterministic Payload & Stateful Race-Plan Generator
- **เป้าหมาย:** สร้าง single-field mutations ที่ reproducible ด้วย `--seed`, รักษาความแม่นยำของ JSON literal และสร้าง stateful `race_plans`
- **ไฟล์ที่เกี่ยวข้อง:** [generate_payloads.py](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py)
- **สถานะ MVP:** เสร็จสมบูรณ์ (86 mutation cases, 3 race plans สำหรับ `orders-openapi.yaml`)
- **ข้อค้นพบจากการทบทวนโค้ดจริง:**
  1. **Hardcode path `"/orders"` สำหรับ `truncated_malformed_json` (`P1`):**
     - ที่ [generate_payloads.py:413](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L413) เขียน `if profile == "full" or endpoint["path"] == "/orders":` ทำให้ผูกกับ demo spec เกินไป หากนำไปใช้กับ OpenAPI อื่นจะไม่สร้างเคส `truncated_malformed_json` ใน `standard` profile
  2. **Hardcode ชื่อโดเมนใน `_find_setup_and_verify` (`P1`):**
     - ที่ [generate_payloads.py:502](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L502), [generate_payloads.py:526](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L526) และ [generate_payloads.py:557](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L557) hardcode ชื่อตัวแปร `${orderId}` และที่ [generate_payloads.py:519](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L519)–[generate_payloads.py:520](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L520) hardcode field invariants `charge_count` / `remaining_stock`
  3. **ยังไม่มี mutation สำหรับ `query` parameters (`P1`):**
     - ฟังก์ชัน `_parameter_cases` ที่ [generate_payloads.py:432](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L432) สร้างเคสให้เฉพาะ `in: path` และ (เมื่อ `--profile full`) `in: header` แต่ข้าม `in: query` ทั้งหมด
  4. **`rng = random.Random(seed)` ไม่ได้ถูกใช้งานจริง (`P2`):**
     - ที่ [generate_payloads.py:644](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L644) และ [generate_payloads.py:671](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L671) เรียก `_ = rng.random()` ทิ้งไว้ ความ deterministic มาจาก SHA-256 `_stable_id(seed, ...)` และลำดับลูปคงที่อยู่แล้ว
  5. **ความขัดแย้งใน `idempotency_conflict_burst` สำหรับ endpoint ที่ไม่มี `amount` (`P2`):**
     - หาก body ไม่มี `amount` จะเติม `_gremlin_conflict: "variant-b"` ซึ่ง server ที่ strip unknown field อาจถือว่า body เหมือนกัน ควรแก้ฟิลด์ที่อยู่ใน schema จริงก่อน
  6. **ยังไม่มีกลไก `--max-cases` หรือ budget hint:**
     - OpenAPI ขนาดใหญ่ (30+ endpoints) อาจสร้างเคสเกิน default `--max-requests 200` ทำให้ race plans ไม่ได้รันเมื่อ runner ชน budget ระหว่างช่วง mutation
- **งานปรับปรุงที่แนะนำ:**
  - เปลี่ยนเงื่อนไข `truncated_malformed_json` เป็นเลือก endpoint แรกที่มี `requestBody` (ใน `standard`) และทุก endpoint (ใน `full`)
  - เปลี่ยน `${orderId}` เป็น `${resourceId}` แบบทั่วไป และรองรับไฟล์/พารามิเตอร์ `--invariants <json>` สำหรับ custom `verifyStep` invariants (คง auto-detection เดิมเป็นค่า fallback ที่บันทึกไว้ชัด)
  - เพิ่ม `query` parameter mutations ใน `_parameter_cases` (เช่น wrong type, negative numeric, zero-width space, invalid date/enum)
  - ลบ `rng` ที่ไม่ได้ใช้ หรือนำไปใช้กับฟีเจอร์ optional sampling/order shuffling อย่างมีความหมาย
  - เมื่อเลือก `body_b` ใน `idempotency_conflict_burst` ให้เปลี่ยนฟิลด์จริงใน schema (เช่น `string` หรือ `integer` หรือ `enum` ตัวถัดไป) ก่อน fallback เป็น `_gremlin_conflict`
  - ออก `estimatedRequests` summary field ใน `payloads.json` และให้ runner เตือนล่วงหน้าเมื่อเกิน `--max-requests`
- **Acceptance Criteria:**
  - สเปคที่ไม่ใช่ `/orders` (เช่น `/users/{id}/archive`) ยังคงได้ `truncated_malformed_json`, `query` mutations, และ `${resourceId}` race plan ที่รันได้จริง
  - รัน `--seed 42` สองครั้งได้ผล byte-for-byte เหมือนกัน และเปลี่ยน `--seed 99` ได้ case IDs ต่างกัน

---

### Phase 5: Safety-Guarded Runner & Anomaly Classification
- **เป้าหมาย:** รัน baseline, mutation pool และ burst waves ภายใต้ guardrails เข้มงวด พร้อมตรวจจับ anomaly และจัดกลุ่ม root-cause clusters
- **ไฟล์ที่เกี่ยวข้อง:** [runner.mjs](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs)
- **สถานะ MVP:** เสร็จสมบูรณ์และใช้งานได้จริงใน E2E verification
- **ข้อค้นพบจากการทบทวนโค้ดจริง:**
  1. **ยังไม่ได้ตรวจ `inv.maxDistinct2xxBodies` ที่ generator ส่งมา (`P0`):**
     - `generate_payloads.py` ใส่ `"maxDistinct2xxBodies": 1` ที่ [generate_payloads.py:632](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L632) แต่ใน `runner.mjs` (บริเวณ [runner.mjs:751](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs#L751)) ตรวจเฉพาะ `max2xx`, `forbid5xx`, และ `forbidConflicting2xx` (เทียบ *request* body เท่านั้น ไม่ได้เทียบ *response* body)
  2. **Redirect ออกนอก allowlist ถูก label ผิดเป็น `body_mismatch` (`P1`):**
     - ที่ [runner.mjs:351](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs#L351) และ [runner.mjs:370](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs#L370) รายงาน blocked external `3xx` redirect เป็น `anomaly: "body_mismatch"` ซึ่งทำให้สับสนกับ numeric corruption ควรแยกเป็น `anomaly: "unexpected_redirect"`
  3. **สูญเสีย secondary anomaly เมื่อเกิดทั้ง `body_mismatch` และ `unexpected_2xx_on_invalid` (`P1`):**
     - เช่น `amount: 10.005` ได้ `201` และคืน `10.01` — ปัจจุบัน return แค่ `body_mismatch` และทิ้งข้อมูลว่าผิด `reject_4xx` ไป ควรเพิ่มฟิลด์ `secondaryAnomalies: []`
  4. **Race `sampleCurlCmd` เก็บแค่ request เดียว (`P1`):**
     - ที่ [runner.mjs:763](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs#L763) เก็บเฉพาะ `responses[0]` ทำให้สำหรับ `idempotency_conflict_burst` ผู้ใช้ไม่เห็น payload คู่ที่ขัดแย้งกัน (`body_b`) ใน `sampleCurlCmd`
  5. **Cluster key รวมทุก `unexpected_2xx_on_invalid` ที่ status เดียวกัน (`P2`):**
     - ที่ [runner.mjs:459](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs#L459) และ [runner.mjs:464](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs#L464) ใช้ `${method}|${path}|${anomaly}|${status}` จึงรวมคนละ root cause (เช่น `amount` กับ `items[].unit_price`) ไว้ cluster เดียว
  6. **Partial wave accounting & CI exit code (`P2`):**
     - หาก budget หมดกลาง race wave ควรติด `partialWave: true` ใน `raceResults`
     - CLI ปัจจุบัน exit `0` เสมอแม้พบ `Critical` anomaly — ควรเพิ่ม `--fail-on-anomaly [critical|high|any]` (ค่าเริ่มต้นยังคงไม่บังคับ fail เพื่อไม่ให้ demo step พัง)
- **งานปรับปรุงที่แนะนำ:**
  - Implement การตรวจ `inv.maxDistinct2xxBodies` (โดย normalize/ตัด volatile fields อย่าง `id`/`created_at` หรือรายงานชัดเจนเมื่อ raw JSON response ต่างกัน)
  - เพิ่ม anomaly type `unexpected_redirect` และอัปเดต `SKILL.md` + `report-template.md` ให้ตรงกัน
  - เพิ่ม `secondaryAnomalies` ใน `caseResults` และ `sampleCurlCmds: []` ใน `raceResults` (เก็บทั้ง `body_a` และ `body_b` เมื่อเกิด conflict)
  - ปรับ cluster key ให้รวม `category` (หรือ option `--cluster-by field`) และระบุ `partialWave`
  - เพิ่ม `--dry-run` (แสดงจำนวน estimated requests + target host validation โดยไม่ยิงจริง) และ `--fail-on-anomaly`
- **Acceptance Criteria:**
  - Unit tests ตรวจ `maxDistinct2xxBodies`, `unexpected_redirect`, `secondaryAnomalies`, และ partial wave / budget exhaustion ได้ครบถ้วน
  - Sensitive headers ยังคงถูก redact เป็น `[REDACTED]` ทั้งใน `curlCmd` และ `sampleCurlCmds` โดยรักษา `Idempotency-Key` ไว้

---

### Phase 6: Skill Documentation, References & README
- **เป้าหมาย:** จัดทำคู่มือ orchestration, guardrail consent flow, catalog, report template และวิธีรัน end-to-end ที่ตรงกับพฤติกรรมของสคริปต์จริง
- **ไฟล์ที่เกี่ยวข้อง:**
  - [SKILL.md](/Users/bic-sarawut/Project/Gremlin/SKILL.md)
  - [edge-catalog.md](/Users/bic-sarawut/Project/Gremlin/references/edge-catalog.md)
  - [report-template.md](/Users/bic-sarawut/Project/Gremlin/references/report-template.md)
  - [README.md](/Users/bic-sarawut/Project/Gremlin/README.md)
- **สถานะ MVP:** เสร็จสมบูรณ์ ใช้งานได้จริง
- **ข้อค้นพบจากการทบทวนโค้ดจริง:**
  1. [SKILL.md](/Users/bic-sarawut/Project/Gremlin/SKILL.md) ระบุ Workflow **5 ขั้นตอน (Steps 1–5)** แต่คำอธิบายในแผน/prompt เดิมบางจุดเรียกว่า "4-step workflow" — ควรยึดเป็น **5-step workflow** ให้สอดคล้องกันทุกเอกสาร
  2. ยังไม่มีแนวทางประเมิน `--max-requests` เมื่อเปิด `--profile full` หรือสเปคขนาดใหญ่
  3. [README.md](/Users/bic-sarawut/Project/Gremlin/README.md) ยังไม่มีหัวข้ออธิบายการติดตั้ง/เชื่อมต่อ Gremlin เป็น Agent Skill และยังไม่มีตาราง exit codes / anomaly types ครบชุด
- **งานปรับปรุงที่แนะนำ:**
  - อัปเดต [SKILL.md](/Users/bic-sarawut/Project/Gremlin/SKILL.md) และ [report-template.md](/Users/bic-sarawut/Project/Gremlin/references/report-template.md) เพิ่ม `unexpected_redirect` และ `secondaryAnomalies` เมื่อ Phase 5 เสร็จ
  - เพิ่มตาราง Anomaly Types, Exit Codes, และวิธีประเมิน request budget ใน [README.md](/Users/bic-sarawut/Project/Gremlin/README.md)
  - เพิ่มตัวอย่างการใช้ `mktemp -d` แทน `/tmp/gremlin-*.json` แบบคงที่ เพื่อไม่ให้ไฟล์ผลลัพธ์ชนกันเมื่อรันหลายรอบพร้อมกัน
- **Acceptance Criteria:**
  - เอกสารทุกไฟล์อ้างชื่อ CLI flags, anomaly names, และจำนวน steps ตรงกับโค้ดจริง 100%

---

### Phase 7: Automated Unit & Integration Test Suites
- **เป้าหมาย:** ป้องกัน regression ด้วย built-in `unittest` และ `node --test` โดยไม่เพิ่ม dependencies
- **ไฟล์ที่เกี่ยวข้อง:**
  - [test_gremlin.py](/Users/bic-sarawut/Project/Gremlin/tests/test_gremlin.py)
  - [test_runner.mjs](/Users/bic-sarawut/Project/Gremlin/tests/test_runner.mjs)
- **สถานะ MVP:** เสร็จสมบูรณ์ (`7/7` Python, `5/5` Node passed)
- **ข้อค้นพบจากการทบทวนโค้ดจริง:**
  1. **Test name ไม่ตรงกับ assertion จริงใน [test_runner.mjs](/Users/bic-sarawut/Project/Gremlin/tests/test_runner.mjs) (`P0`):**
     - เทสชื่อ *"runner enforces maxRequests cap and detects demo server bugs cleanly"* ส่ง `maxRequests: 50` กับเคสรวม ~10 requests จึง **ไม่ได้พิสูจน์ว่า `max_requests_reached` ทำงานจริง**
  2. **ยังขาด unit tests สำคัญหลายจุด (`P1`):**
     - `parse_schema.py`: `oneOf`/`anyOf`, `number` `maximum` clamping, non-local `$ref` rejection, nested block sequence (`- - a`)
     - `generate_payloads.py`: `--profile full`, `query` parameter cases, different seeds producing distinct IDs, สเปคที่ไม่ใช่ `/orders`
     - `runner.mjs`: exact `maxRequests` cap cutoff (`maxRequests: 3`), `3xx` external redirect blocking (no-follow + `unexpected_redirect`), `--auth-env` redaction, `idempotency_conflict_burst`, `maxDistinct2xxBodies`, `timeout`, และ `circuit_breaker_high_429_503_rate` (>50% หลัง >=10 requests)
- **งานปรับปรุงที่แนะนำ:**
  - แยกเทส `maxRequests` ออกมาเป็น test case เฉพาะ (เช่น `maxRequests: 3` กับ `cases.length: 10` แล้ว assert `metadata.totalRequestsExecuted === 3` และ `metadata.abortedReason === "max_requests_reached"`)
  - เติม test cases ข้างต้นให้ครบทั้ง Python และ Node
- **Acceptance Criteria:**
  - ทุก guardrail ใน `runner.mjs` และทุก edge case ของ `parse_schema.py` / `generate_payloads.py` มี test ยืนยันชัดเจนแบบ deterministic

---

### Phase 8: Full Verification, Cleanup & Reporting
- **เป้าหมาย:** รัน verification เต็มรูปแบบหลังแก้โค้ดทุกครั้ง เก็บหลักฐานผลลัพธ์จริง และยืนยันว่าไม่มี background process ค้าง
- **สถานะ MVP:** เสร็จสมบูรณ์ (ยืนยัน `Port 4010 is free`)
- **งานปรับปรุงที่แนะนำ:**
  - เปลี่ยน verification runbook จาก `/tmp/gremlin-*.json` เป็น `WORK_DIR=$(mktemp -d)` และลบอัตโนมัติใน `trap` (หรือเก็บไว้เมื่อ debug ด้วย flag)
  - ตรวจทั้ง `python3 -m unittest discover -s tests -v`, `node --test tests/test_runner.mjs`, และ E2E pipeline หลังการแก้แต่ละรอบ
  - ยืนยัน process/port ด้วย `lsof -nP -iTCP:4010 -sTCP:LISTEN` แทน `pgrep -f` (เพื่อไม่ให้ shell จับ command line ของตัวเอง)
- **Acceptance Criteria:**
  - Unit tests ผ่าน 100%, E2E ตรวจพบทุก bug class ที่ตั้งใจไว้โดยไม่มี false positive ปะปน, และพอร์ต `4010` ว่างหลังจบ

---

## 3. สเปคการแก้ไขละเอียดก่อนเริ่ม Implement (P0 + P1 Blueprint)

ส่วนนี้ระบุรายละเอียดระดับฟังก์ชัน, Data Contract, Edge Cases, และแผนการทดสอบสำหรับ **รายการ P0 + P1 ทั้ง 6 ข้อ** เพื่อให้ลงมือแก้โค้ดได้ตรงกันทั้งโปรเจกต์โดยไม่มีพฤติกรรมขัดแย้งข้ามไฟล์

### [x] 3.1 `P0` — Phase 5: ตรวจ `inv.maxDistinct2xxBodies` ใน [runner.mjs](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs)
- **ตำแหน่งเป้าหมาย:** [runner.mjs:751](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs#L751) (race wave evaluator)
- **แนวทางแก้ไข:**
  1. เพิ่ม helper `canonicalizeJsonText(text)`:
     - หาก `JSON.parse(text)` สำเร็จ ให้เรียง key ของ object แบบ recursive (`Object.keys(v).sort()`) แล้วคืน `JSON.stringify(sorted)` เพื่อป้องกัน false positive จากลำดับ key หรือ whitespace ที่ต่างกัน
     - **ห้ามตัด** `id` หรือ `created_at` ออก เพราะหาก server สร้าง resource คนละ ID ภายใต้ `Idempotency-Key` เดียวกันถือเป็นบั๊ก idempotency จริง
     - หากไม่ใช่ JSON (เช่น `""` จาก `204 No Content` หรือ plain text) ให้คืน `String(text).trim()`
  2. เพิ่มการตรวจ invariant หลังบล็อก `forbidConflicting2xx`:
     - เมื่อ `inv.maxDistinct2xxBodies !== undefined && twoXxResponses.length > 1`
     - คำนวณ `distinct2xxBodies = new Set(twoXxResponses.map((r) => canonicalizeJsonText(r.resp.bodyText || "")))`
     - หาก `distinct2xxBodies.size > inv.maxDistinct2xxBodies` ให้ push ข้อความ:
       `Expected at most ${inv.maxDistinct2xxBodies} distinct 2xx response body(ies), observed ${distinct2xxBodies.size}`
  3. เพิ่ม metadata ใน `raceResults[]`:
     - `distinct2xxBodyCount` (จำนวน distinct canonical 2xx response bodies)
     - `truncatedByBudget` (`boolean`: `true` เมื่อ `reservedReqs.length < waveLimit`)
- **Edge cases:**
  - `204 No Content` ทุก response คืน `""` → `distinct2xxBodyCount === 1` (ไม่เกิด false positive)
  - Server ตอบ JSON เหมือนกันทุกฟิลด์แต่สลับลำดับ key → `distinct2xxBodyCount === 1`
  - Server ตอบ `id` ต่างกัน (`ord_2` vs `ord_3`) หรือ `amount` ต่างกัน (`49.95` vs `99.95`) → flag `race_inconsistency`
- **Unit Test ที่ต้องเพิ่ม:** ใน [test_runner.mjs](/Users/bic-sarawut/Project/Gremlin/tests/test_runner.mjs) ทดสอบ mock server ที่รับ `idempotency_conflict_burst` แล้วตอบ `201` ด้วย body เดียวกัน (สลับ key order → `none`) เทียบกับตอบ `id` หรือ `amount` ต่างกัน (`race_inconsistency`)

---

### [x] 3.2 `P0` — Phase 7: ทดสอบ `maxRequests` cutoff จริงใน [test_runner.mjs](/Users/bic-sarawut/Project/Gremlin/tests/test_runner.mjs)
- **ตำแหน่งเป้าหมาย:** เทส *"runner enforces maxRequests cap and detects demo server bugs cleanly"* ใน [test_runner.mjs](/Users/bic-sarawut/Project/Gremlin/tests/test_runner.mjs)
- **แนวทางแก้ไข:** แยกออกเป็น 3 เทสที่ตรวจชัดเจน:
  1. `"runner detects demo server bugs cleanly"`: คงการตรวจ Bug 1/2/3 กับ `createDemoServer()`
  2. `"runner enforces exact maxRequests cap and aborts with max_requests_reached"`:
     - สร้าง mock server ที่นับ `receivedCount`
     - ส่ง `1` baseline + `10` mutation cases + `1` race plan ด้วย `maxRequests: 3, concurrency: 1`
     - Assert: `totalRequestsExecuted === 3`, `receivedCount === 3`, `abortedReason === "max_requests_reached"`, `raceResults.length === 0`
  3. `"runner marks race wave truncatedByBudget when maxRequests expires mid-wave"`:
     - ส่ง `0` baselines + `0` cases + `1` race plan (`1` setup + `5` burst + `1` verify) ด้วย `maxRequests: 4, concurrency: 5`
     - Assert: `totalRequestsExecuted === 4`, `abortedReason === "max_requests_reached"`, `raceResults[0].executedCount === 3`, `raceResults[0].truncatedByBudget === true`
- **Acceptance Criteria:** ทุก assertion ตรวจค่า cutoff และจำนวน request ฝั่ง server จริง

---

### [x] 3.3 `P1` — Phase 2: แก้ precision check ของ `items[].unit_price` และ `POST /orders/:id/pay` ใน [server.mjs](/Users/bic-sarawut/Project/Gremlin/demo/server.mjs)
- **ตำแหน่งเป้าหมาย:** [server.mjs:122](/Users/bic-sarawut/Project/Gremlin/demo/server.mjs#L122) (และ validation ใน `POST /orders/:id/pay`)
- **แนวทางแก้ไข:**
  1. เพิ่ม helper `hasAtMostTwoDecimals(value)`:
     ```js
     function hasAtMostTwoDecimals(value) {
       return (
         typeof value === "number" &&
         Number.isFinite(value) &&
         value > 0 &&
         value <= 1000000 &&
         /^\d+(?:\.\d{1,2})?$/.test(String(value))
       );
     }
     ```
     - ตรวจสอบกรณีสำคัญ:
       - `0.30000000000000004` → `String(...)` = `"0.30000000000000004"` → **rejected (`400`)**
       - `10.005` / `19.999` / `0.001` / `1e-7` → **rejected (`400`)**
       - `49.95` / `10.5` / `20` / `0.01` → **accepted**
  2. ใช้ `!hasAtMostTwoDecimals(item.unit_price)` แทน `Math.abs(Math.round(item.unit_price * 100) - item.unit_price * 100) > 1e-9` ใน `validateOptionalOrderFields`
  3. ใช้ `!hasAtMostTwoDecimals(body.amount)` ใน `POST /orders/:id/pay` ด้วย (เพื่อให้ Bug 2 ถูกจำกัดไว้เฉพาะ `POST /orders` `amount` ไม่ปนข้ามฟิลด์)
  4. **ไม่แก้** `POST /orders` `amount` (ยังคง Bug 2 ไว้ตามตั้งใจสำหรับ demo)
- **Acceptance Criteria:**
  - ใน E2E run กับ `orders-openapi.yaml`, `items[].unit_price = 0.30000000000000004` ได้ `400` (`anomaly: "none"`)
  - `cluster_2` (`unexpected_2xx_on_invalid`) เหลือเฉพาะ `amount` (`negative_zero`, `negative_one`, `negative_extreme_decimal`)

---

### [x] 3.4 `P1` — Phase 3: Clamp `number` / `integer` baseline ตาม `maximum` และ `exclusive*` ใน [parse_schema.py](/Users/bic-sarawut/Project/Gremlin/scripts/parse_schema.py)
- **ตำแหน่งเป้าหมาย:** [parse_schema.py:760](/Users/bic-sarawut/Project/Gremlin/scripts/parse_schema.py#L760)–[822](/Users/bic-sarawut/Project/Gremlin/scripts/parse_schema.py#L822) (`synthesize_baseline_value`)
- **แนวทางแก้ไข:**
  1. เพิ่ม helper `_resolve_numeric_bounds(schema)` รองรับทั้ง OpenAPI 3.0 (`minimum`/`maximum` + boolean `exclusiveMinimum`/`exclusiveMaximum`) และ OpenAPI 3.1 (numeric `exclusiveMinimum`/`exclusiveMaximum`)
  2. ใช้ `decimal.Decimal` (stdlib) แทน binary `float` เมื่อ snap ตาม `multipleOf` เพื่อไม่ให้เกิด drift เช่น `9.999999999999998`
  3. ลำดับการเลือกค่า baseline ของ `number`:
     - ค่าตั้งต้น: `Decimal("49.95")` สำหรับฟิลด์ `price`/`amount`/`total`, มิฉะนั้น `Decimal("10.5")` (หรือ `min_bound`)
     - หากต่ำกว่า `min_bound` ให้ดันขึ้นให้ผ่านขอบล่าง (บวก `step = multipleOf or Decimal("0.01")` เมื่อ exclusive)
     - หากสูงกว่า `max_bound`:
       - หากมีทั้ง `min_bound` และ `max_bound` ให้ใช้ค่ากึ่งกลาง `(min_bound + max_bound) / 2` แล้ว snap ด้วย `multipleOf` ให้อยู่ในช่วงที่ถูกต้อง
       - หากมีเฉพาะ `max_bound` ให้ปัดลงด้วย `multipleOf` (หรือ `max_bound - step` เมื่อ exclusive)
     - คืน `float(val)` (หรือ `int(val)` เมื่อ `schema_type == "integer"`)
  4. ใช้ `_resolve_numeric_bounds` กับ `schema_type == "integer"` ด้วย (เช่น `minimum: 0, maximum: 0` หรือ `minimum: 1, exclusiveMaximum: 5`)
- **Unit Test ที่ต้องเพิ่ม:** ใน [test_gremlin.py](/Users/bic-sarawut/Project/Gremlin/tests/test_gremlin.py) ทดสอบ `amount` ที่มี `maximum: 10`, `minimum: 0, exclusiveMinimum: true, maximum: 1`, และ `multipleOf: 0.05`

---

### [x] 3.5 `P1` — Phase 4: ถอด hardcode demo และเพิ่ม `query` param mutations ใน [generate_payloads.py](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py)
- **ตำแหน่งเป้าหมาย:**
  - [generate_payloads.py:413](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L413) (`truncated_malformed_json`)
  - [generate_payloads.py:432](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L432) (`_parameter_cases`)
  - [generate_payloads.py:502](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L502), [519](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L519)–[520](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L520), [526](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L526), [557](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py#L557) (`_find_setup_and_verify` และ `_build_race_plans`)
- **แนวทางแก้ไข:**
  1. **`truncated_malformed_json` แบบทั่วไป:**
     - เพิ่ม flag `include_truncated_json` ใน `_structural_endpoint_cases`: ใน `standard` profile ให้สร้างบน endpoint แรกที่มี `requestBody` (mutating ก่อน, fallback เป็นตัวแรก); ใน `full` profile ให้สร้างทุก endpoint ที่มี `requestBody`
  2. **ชื่อตัวแปร `${resourceId}` แบบทั่วไป:**
     - เปลี่ยน `"orderId"` → `"resourceId"` และ `${orderId}` → `${resourceId}` ทั้งหมดใน `generate_payloads.py`
     - อัปเดต assertion ใน [test_gremlin.py](/Users/bic-sarawut/Project/Gremlin/tests/test_gremlin.py) ให้ตรวจ `"/orders/${resourceId}/pay"` (`runner.mjs` รองรับชื่อตัวแปรใด ๆ อยู่แล้ว)
  3. **Custom Invariants ผ่าน `--invariants <json>`:**
     - เพิ่ม CLI option `--invariants <path>` รับ mapping เช่น `{"POST /orders/{id}/pay": [{"field": "charge_count", "op": "<=", "value": 1}]}`
     - เมื่อไม่ระบุ `--invariants` ให้ใช้ตาราง heuristic fallback (`HEURISTIC_VERIFY_INVARIANTS`) ที่แยกเป็น constant ชัดเจน (จับเฉพาะฟิลด์ที่ปรากฏใน `responseFields` ของ `GET` endpoint)
     - ใส่ `"invariantSource": "custom" | "heuristic"` ใน `verifyStep` เพื่อให้ report ระบุที่มาโปร่งใส
  4. **เพิ่ม `query` parameter mutations ใน `_parameter_cases`:**
     - คง `validBaseline` ของ `body`/`pathParams`/`headers` เดิมไว้ แล้วแก้ทีละ query param:
       - `enum`: `"__GREMLIN_INVALID_ENUM__"` (`reject_4xx`)
       - `integer` / `number`: `"-1"` (เมื่อ `minimum >= 0` → `reject_4xx`) และ `"not-a-number"` (`reject_4xx`)
       - `temporal` (`format: date` / `date-time`): `"2026-02-29"` หรือ `"2026-02-29T10:00:00Z"` (`reject_4xx`)
       - `string`: `"value\u200bprobe"` (`accept_or_reject_safely`), และใน `full` profile เพิ่ม `"A" * 4096` (`accept_or_reject_safely`)
- **Unit Test ที่ต้องเพิ่ม:** ใน [test_gremlin.py](/Users/bic-sarawut/Project/Gremlin/tests/test_gremlin.py) ทดสอบสเปคที่ไม่ใช่ `/orders` (เช่น `/users/{id}/archive?limit=10`), `--invariants` custom override, และ query param mutations (enum/numeric/temporal/string)

---

### [x] 3.6 `P1` — Phase 5: แยก `unexpected_redirect`, เพิ่ม `secondaryAnomalies`, และเก็บ `sampleCurlCmds` ใน [runner.mjs](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs)
- **ตำแหน่งเป้าหมาย:**
  - [runner.mjs:351](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs#L351)–[375](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs#L375) (`classifyMutationResult`)
  - [runner.mjs:763](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs#L763) (`raceResults` sample curl)
- **แนวทางแก้ไข:**
  1. **`unexpected_redirect`:**
     - เมื่อ `status >= 300 && status < 400` และมี `Location` ที่ชี้ไปยัง protocol อื่น (ไม่ใช่ `http:`/`https:`) หรือ hostname ที่ไม่ใช่ loopback และไม่อยู่ใน `allowHosts` ให้คืน `anomaly: "unexpected_redirect"` แทน `"body_mismatch"`
     - จัด severity ใน `buildRootCauseClusters` ของ `unexpected_redirect` เป็น `"high"`
  2. **`secondaryAnomalies`:**
     - ปรับ `classifyMutationResult` ให้คืน `{ anomaly, detail, secondaryAnomalies }` (default `[]`)
     - รวบรวม findings จาก `2xx` ทั้ง `checkEchoExact` (`body_mismatch`) และ `expectedOutcome === "reject_4xx"` (`unexpected_2xx_on_invalid`)
     - คงลำดับความสำคัญให้ `anomaly` หลักเป็น `body_mismatch` ก่อน `unexpected_2xx_on_invalid` (backward-compatible กับเทสเดิม) แล้วใส่ตัวที่เหลือใน `secondaryAnomalies: [{ anomaly, detail }]`
     - บันทึก `secondaryAnomalies` ใน `results.cases[]` และเพิ่ม `summary.secondaryAnomalyCounts` โดย **ไม่นับซ้ำ** ใน `summary.totalAnomalies`
  3. **`sampleCurlCmds` ใน `raceResults[]`:**
     - สร้าง `sampleCurlCmds` (max 2 รายการ):
       - `duplicate_burst`: เก็บ `buildCurlCmd` ของ response แรก
       - `idempotency_conflict_burst`: เก็บ `buildCurlCmd` ของแต่ละ **distinct request body** ที่ได้ `2xx` (สูงสุด 2 ตัว เช่นทั้ง `amount: 49.95` และ `amount: 99.95` ภายใต้ `Idempotency-Key` เดียวกัน) หาก `2xx` น้อยกว่า 2 ให้ fallback เก็บ distinct sent bodies
     - คงฟิลด์ `sampleCurlCmd: sampleCurlCmds[0] || ""` เพื่อ backward compatibility
- **Cross-file Updates ที่ต้องทำควบคู่:**
  - อัปเดต [SKILL.md](/Users/bic-sarawut/Project/Gremlin/SKILL.md) (Severity Rubric เพิ่ม `unexpected_redirect` และอธิบาย `secondaryAnomalies`)
  - อัปเดต [report-template.md](/Users/bic-sarawut/Project/Gremlin/references/report-template.md) (รองรับ `sampleCurlCmds` หลายคำสั่งสำหรับ conflict burst)
  - อัปเดต [README.md](/Users/bic-sarawut/Project/Gremlin/README.md) (document `--invariants`, anomaly list ครบชุด)
- **Unit Test ที่ต้องเพิ่ม:** ใน [test_runner.mjs](/Users/bic-sarawut/Project/Gremlin/tests/test_runner.mjs) ทดสอบ `302` ไป `https://evil.example/cb` → `unexpected_redirect`, `10.005` → `body_mismatch` + `secondaryAnomalies: [{ anomaly: "unexpected_2xx_on_invalid", ... }]`, และ `idempotency_conflict_burst` → `sampleCurlCmds.length === 2` ที่มีค่า `49.95` และ `99.95` และ redacted `Authorization`

---

## 4. ลำดับการ Implement และ P2 Backlog

### ลำดับแนะนำสำหรับรอบ P0 + P1 (ตาม dependency order)
1. **Batch 1 (Demo & Schema Contract):** ข้อ `3.3` ([server.mjs](/Users/bic-sarawut/Project/Gremlin/demo/server.mjs)) + ข้อ `3.4` ([parse_schema.py](/Users/bic-sarawut/Project/Gremlin/scripts/parse_schema.py))
2. **Batch 2 (Generator):** ข้อ `3.5` ([generate_payloads.py](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py))
3. **Batch 3 (Runner):** ข้อ `3.1` + ข้อ `3.6` ([runner.mjs](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs))
4. **Batch 4 (Tests & Docs):** ข้อ `3.2` + tests ที่เพิ่มใน [test_gremlin.py](/Users/bic-sarawut/Project/Gremlin/tests/test_gremlin.py) / [test_runner.mjs](/Users/bic-sarawut/Project/Gremlin/tests/test_runner.mjs) + sync [SKILL.md](/Users/bic-sarawut/Project/Gremlin/SKILL.md) / [report-template.md](/Users/bic-sarawut/Project/Gremlin/references/report-template.md) / [README.md](/Users/bic-sarawut/Project/Gremlin/README.md)
5. **Batch 5 (Full Verification):** รัน Section 5 ด้านล่างและยืนยันว่า `cluster_2` สะอาดและทุก test ผ่าน 100%

### ตารางสรุป Backlog (P0–P2)

| Priority | Phase | รายการปรับปรุง | ไฟล์เป้าหมาย |
| --- | --- | --- | --- |
| **P0** | Phase 5 | Implement การตรวจ `inv.maxDistinct2xxBodies` + `distinct2xxBodyCount` + `truncatedByBudget` (สเปค `3.1`) | [runner.mjs](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs) |
| **P0** | Phase 7 | แยกและเพิ่ม test ที่ assert `maxRequests` cutoff จริง + partial wave (สเปค `3.2`) | [test_runner.mjs](/Users/bic-sarawut/Project/Gremlin/tests/test_runner.mjs) |
| **P1** | Phase 2 | แก้ `items[].unit_price` และ `/pay` precision check ด้วย `hasAtMostTwoDecimals` (สเปค `3.3`) | [server.mjs](/Users/bic-sarawut/Project/Gremlin/demo/server.mjs) |
| **P1** | Phase 3 | Clamp `number`/`integer` baseline ด้วย `maximum`/`exclusive*` + `Decimal` (สเปค `3.4`) | [parse_schema.py](/Users/bic-sarawut/Project/Gremlin/scripts/parse_schema.py) |
| **P1** | Phase 4 | ถอด hardcode `"/orders"` / `${orderId}` / `charge_count` + `--invariants` + `query` mutations (สเปค `3.5`) | [generate_payloads.py](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py) |
| **P1** | Phase 5 | แยก `unexpected_redirect`, เพิ่ม `secondaryAnomalies`, เก็บ `sampleCurlCmds` + sync docs (สเปค `3.6`) | [runner.mjs](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs), [SKILL.md](/Users/bic-sarawut/Project/Gremlin/SKILL.md), [report-template.md](/Users/bic-sarawut/Project/Gremlin/references/report-template.md), [README.md](/Users/bic-sarawut/Project/Gremlin/README.md) |
| **P2** | Phase 2–6 | `[x]` `safeDecodePathParam`, nested `- - ` YAML guard, camelCase semantic tags, ลบ unused `rng` + schema-field conflict body + `estimatedRequests`, `--dry-run` / `--fail-on-anomaly` + `clusterKey` แยก `category`, `high_429_503_rate` & `oneOf`/`anyOf` tests, อัปเดต docs + `mktemp -d` | [server.mjs](/Users/bic-sarawut/Project/Gremlin/demo/server.mjs), [parse_schema.py](/Users/bic-sarawut/Project/Gremlin/scripts/parse_schema.py), [generate_payloads.py](/Users/bic-sarawut/Project/Gremlin/scripts/generate_payloads.py), [runner.mjs](/Users/bic-sarawut/Project/Gremlin/scripts/runner.mjs), [test_gremlin.py](/Users/bic-sarawut/Project/Gremlin/tests/test_gremlin.py), [test_runner.mjs](/Users/bic-sarawut/Project/Gremlin/tests/test_runner.mjs), [SKILL.md](/Users/bic-sarawut/Project/Gremlin/SKILL.md), [README.md](/Users/bic-sarawut/Project/Gremlin/README.md) |

---

## 5. Verification Runbook (Portable)

```bash
cd /Users/bic-sarawut/Project/Gremlin
python3 --version && node --version
python3 -m unittest discover -s tests -v
node --test tests/test_runner.mjs

WORK_DIR=$(mktemp -d)
python3 scripts/parse_schema.py examples/orders-openapi.yaml --out "$WORK_DIR/spec.json"
python3 scripts/generate_payloads.py --spec "$WORK_DIR/spec.json" --out "$WORK_DIR/payloads.json" --seed 42

node demo/server.mjs > "$WORK_DIR/demo.log" 2>&1 &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true; wait "$SERVER_PID" 2>/dev/null || true; rm -rf "$WORK_DIR"' EXIT

python3 -c '
import time, urllib.request
for _ in range(30):
    try:
        with urllib.request.urlopen("http://127.0.0.1:4010/health", timeout=0.5) as r:
            if r.status == 200:
                break
    except Exception:
        time.sleep(0.1)
else:
    raise SystemExit("Demo server did not become healthy")
'

node scripts/runner.mjs \
  --base-url http://127.0.0.1:4010 \
  --payloads "$WORK_DIR/payloads.json" \
  --out "$WORK_DIR/results.json" \
  --allow-host 127.0.0.1

python3 -c '
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    res = json.load(f)
print(json.dumps(res["summary"], indent=2))
' "$WORK_DIR/results.json"

lsof -nP -iTCP:4010 -sTCP:LISTEN || echo "Port 4010 is free"
```

---

## 6. Out of Scope / Non-Goals (MVP)
- ไม่รองรับการติดตั้ง external npm/pip dependencies (คงหลัก zero runtime bloat)
- ไม่สร้าง exploit payloads จริงสำหรับ SQLi/XSS/SSRF (คงไว้เฉพาะ `non_exploit_boundary_probe`)
- ไม่รองรับ remote/external `$ref` resolution ข้ามเครือข่าย (ป้องกัน SSRF จาก schema ที่ไม่น่าเชื่อถือ)
- ไม่ทำ distributed load generation เกิน bounded local concurrency (`--max-requests` / `--concurrency`)
