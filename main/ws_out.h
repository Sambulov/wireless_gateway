/* Исходящий поток одного соединения WebSocket: кадр данных и управляющий кадр
 * (PONG/CLOSE) — что из них и с какого байта писать дальше, и когда клиента
 * считать пропавшим. Политика без платформы (правило 12, Humble Object):
 * сокета модуль не знает — писать ему дают функцией, время — тиками.
 * Синхронизацию делает вызывающий (транспорт зовёт всё под своим замком кадра).
 *
 * Правила, ради которых модуль и вынесен:
 * - кадр данных пишется частями, с того байта, где остановилась запись;
 * - управляющий кадр уходит только на ГРАНИЦЕ кадров данных (текущий кадр ещё
 *   не начат) и, начавшись, держит данные, пока не допишется: байты данных не
 *   попадают внутрь PONG/CLOSE и наоборот;
 * - начатый управляющий кадр не перезаписывается новым; CLOSE, пришедший в это
 *   время, уходит сразу за ним (RFC 6455 §5.5.1 — отвечать обязательно);
 * - CLOSE поставлен — новый кадр данных не начинается ни до него, ни после:
 *   дописывается только начатый (там же: после CLOSE данных нет);
 * - нет прогресса дольше dead_ticks или ошибка записи — клиент пропал.
 */
#ifndef WS_OUT_H
#define WS_OUT_H

#include <stdint.h>

#include "CodeLib.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Наибольшее тело управляющего кадра (RFC 6455 §5.5). */
#define WS_OUT_CTRL_PAYLOAD_MAX 125

#define WS_OUT_PRIVATE_SIZE     CL_SIZE_OF(1, 176)
typedef struct {
    CL_PRIVATE(WS_OUT_PRIVATE_SIZE);
} ws_out_t;

/* Запись в сокет: сколько байт принято, 0 — сейчас некуда (сокет полон),
 * < 0 — сокет сломан. Ждать внутри нельзя. */
typedef int (*ws_out_write_t)(void *ctx, const uint8_t *data, uint32_t len);

/* Итог записи кадра данных. */
typedef enum {
    WS_OUT_IDLE = 0,     /* кадра нет */
    WS_OUT_PENDING,      /* кадр ещё не дописан или не начат из-за CLOSE */
    WS_OUT_DONE,         /* кадр ушёл целиком (и снят) */
    WS_OUT_DEAD,         /* клиент не принимает или сокет сломан */
} ws_out_result_t;

/* Итог записи управляющего кадра. */
typedef enum {
    WS_OUT_CTRL_IDLE = 0,  /* данные можно слать */
    WS_OUT_CTRL_BLOCKS,    /* управляющий кадр не дописан и держит данные */
    WS_OUT_CTRL_DEAD,      /* клиент не принимает или сокет сломан */
} ws_out_ctrl_result_t;

/* Заголовок кадра (сервер не маскирует, RFC 6455 §5.2), до 10 байт.
 * Возврат — длина заголовка. */
int ws_out_header(uint8_t *hdr, uint32_t len, uint8_t opcode);

void ws_out_reset(ws_out_t *o);

/* Поставить текстовый кадр с телом data (заголовок строит модуль; тело не
 * копируется — живёт до WS_OUT_DONE/сброса). 0 — предыдущий кадр не ушёл. */
uint8_t ws_out_start_text(ws_out_t *o, const uint8_t *data, uint32_t len, uint32_t now);
/* То же для уже собранного кадра (заголовок внутри data). */
uint8_t ws_out_start_raw(ws_out_t *o, const uint8_t *frame, uint32_t len, uint32_t now);

uint8_t ws_out_busy(const ws_out_t *o);         /* кадр данных стоит или пишется */
uint8_t ws_out_at_boundary(const ws_out_t *o);  /* ни байта текущего кадра не ушло */
const uint8_t *ws_out_data(const ws_out_t *o);  /* тело/кадр текущего кадра */
uint32_t ws_out_data_len(const ws_out_t *o);
/* Бросить кадр данных (недописанное — тоже). */
void ws_out_drop(ws_out_t *o);

/* Дописать кадр данных. */
ws_out_result_t ws_out_flush(ws_out_t *o, ws_out_write_t write, void *ctx,
                             uint32_t now, uint32_t dead_ticks);

/* Поставить управляющий кадр opcode (0xA — PONG, 0x8 — CLOSE) с телом
 * payload (≤ WS_OUT_CTRL_PAYLOAD_MAX). Начатый кадр не перезаписывается: PING
 * в это время остаётся без ответа (§5.5.3 — достаточно ответа на последний),
 * CLOSE уйдёт сразу за начатым кадром. 0 — тело слишком длинное. */
uint8_t ws_out_ctrl_stage(ws_out_t *o, uint8_t opcode, const uint8_t *payload,
                          uint32_t len, uint32_t now);
uint8_t ws_out_ctrl_pending(const ws_out_t *o);
void ws_out_ctrl_drop(ws_out_t *o);

/* Дописать управляющий кадр (на границе кадров данных). */
ws_out_ctrl_result_t ws_out_ctrl_flush(ws_out_t *o, ws_out_write_t write, void *ctx,
                                       uint32_t now, uint32_t dead_ticks);

#ifdef __cplusplus
}
#endif

#endif /* WS_OUT_H */
