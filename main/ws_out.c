#include <string.h>

#include "ws_out.h"

typedef struct {
    /* кадр данных: заголовок (свой, для start_text) и тело */
    const uint8_t *data;         /* первым: без дыры выравнивания перед ним размер
                                  * выражается через CL_SIZE_OF и на 32, и на 64 бит */
    uint8_t        hdr[10];
    uint32_t       hdr_len;
    uint32_t       hdr_off;
    uint32_t       len;
    uint32_t       off;
    uint32_t       since;        /* тик постановки или последнего прогресса */
    /* управляющий кадр */
    uint8_t        ctrl[2 + WS_OUT_CTRL_PAYLOAD_MAX];
    uint32_t       ctrl_len;
    uint32_t       ctrl_off;
    uint32_t       ctrl_since;
    uint8_t        ctrl_pending;
    uint8_t        close_after;  /* CLOSE ждёт, пока допишется начатый кадр */
    uint8_t        closing;      /* CLOSE поставлен: новых кадров данных нет */
} ws_out_private_t;

LIB_ASSERRT_STRUCTURE_CAST(ws_out_private_t, ws_out_t, WS_OUT_PRIVATE_SIZE, "ws_out.h");

#define P(o) ((ws_out_private_t *)(o))
#define CP(o) ((const ws_out_private_t *)(o))

int ws_out_header(uint8_t *hdr, uint32_t len, uint8_t opcode) {
    int n = 0;
    hdr[n++] = (uint8_t)(0x80 | opcode);          /* FIN + тип */
    if(len <= 125) {
        hdr[n++] = (uint8_t)len;
    } else if(len <= 0xFFFF) {
        hdr[n++] = 126;
        hdr[n++] = (uint8_t)(len >> 8);
        hdr[n++] = (uint8_t)(len & 0xFF);
    } else {
        hdr[n++] = 127;
        for(int shift = 56; shift >= 0; shift -= 8)
            hdr[n++] = (uint8_t)(((uint64_t)len >> shift) & 0xFF);
    }
    return n;
}

void ws_out_reset(ws_out_t *o) {
    if(o) memset(o, 0, sizeof(*o));
}

/* ── кадр данных ─────────────────────────────────────────────────────────── */

uint8_t ws_out_busy(const ws_out_t *o) {
    return (CP(o)->hdr_len != 0) || (CP(o)->len != 0);
}

uint8_t ws_out_at_boundary(const ws_out_t *o) {
    return (CP(o)->hdr_off == 0) && (CP(o)->off == 0);
}

const uint8_t *ws_out_data(const ws_out_t *o) { return CP(o)->data; }
uint32_t ws_out_data_len(const ws_out_t *o)   { return CP(o)->len; }

void ws_out_drop(ws_out_t *o) {
    ws_out_private_t *p = P(o);
    p->hdr_len = p->hdr_off = 0;
    p->data = NULL;
    p->len = p->off = 0;
}

static uint8_t start(ws_out_t *o, const uint8_t *data, uint32_t len, uint32_t now) {
    ws_out_private_t *p = P(o);
    p->hdr_off = 0;
    p->data    = data;
    p->len     = len;
    p->off     = 0;
    p->since   = now;
    return 1;
}

uint8_t ws_out_start_text(ws_out_t *o, const uint8_t *data, uint32_t len, uint32_t now) {
    if(!o || ws_out_busy(o) || (data == NULL && len)) return 0;
    P(o)->hdr_len = (uint32_t)ws_out_header(P(o)->hdr, len, 0x1);   /* 0x1 — text */
    return start(o, data, len, now);
}

uint8_t ws_out_start_raw(ws_out_t *o, const uint8_t *frame, uint32_t len, uint32_t now) {
    if(!o || ws_out_busy(o) || frame == NULL || len == 0) return 0;
    P(o)->hdr_len = 0;
    return start(o, frame, len, now);
}

ws_out_result_t ws_out_flush(ws_out_t *o, ws_out_write_t write, void *ctx,
                             uint32_t now, uint32_t dead_ticks) {
    ws_out_private_t *p = P(o);
    if(!ws_out_busy(o)) return WS_OUT_IDLE;
    if(p->closing && ws_out_at_boundary(o)) return WS_OUT_PENDING;
    uint32_t before = p->hdr_off + p->off;
    /* Ожидания нет: остаток допишет следующий вызов. Ограничение числа проходов —
     * чтобы один быстрый клиент не держал вызывающего бесконечно. */
    for(int i = 0; i < 32; i++) {
        const uint8_t *src;
        uint32_t left;
        uint8_t in_hdr = (p->hdr_off < p->hdr_len);
        if(in_hdr) { src = p->hdr + p->hdr_off; left = p->hdr_len - p->hdr_off; }
        else       { src = p->data + p->off;    left = p->len - p->off; }
        if(left == 0) break;
        int rc = write(ctx, src, left);
        if(rc < 0) return WS_OUT_DEAD;
        if(rc == 0) break;                         /* места в сокете нет */
        if((uint32_t)rc > left) rc = (int)left;
        if(in_hdr) p->hdr_off += (uint32_t)rc;
        else       p->off     += (uint32_t)rc;
        if((p->hdr_off >= p->hdr_len) && (p->off >= p->len)) break;
    }
    if((p->hdr_off >= p->hdr_len) && (p->off >= p->len)) {
        ws_out_drop(o);
        return WS_OUT_DONE;
    }
    if((p->hdr_off + p->off) > before) {
        p->since = now;                            /* прогресс — отсчёт заново */
    } else if((uint32_t)(now - p->since) > dead_ticks) {
        return WS_OUT_DEAD;
    }
    return WS_OUT_PENDING;
}

/* ── управляющий кадр ────────────────────────────────────────────────────── */

uint8_t ws_out_ctrl_pending(const ws_out_t *o) { return CP(o)->ctrl_pending; }

void ws_out_ctrl_drop(ws_out_t *o) {
    ws_out_private_t *p = P(o);
    p->ctrl_pending = 0;
    p->ctrl_off     = 0;
    p->close_after  = 0;
}

static void ctrl_set(ws_out_private_t *p, uint8_t opcode, const uint8_t *payload,
                     uint32_t len, uint32_t now) {
    int h = ws_out_header(p->ctrl, len, opcode);
    if(len) memcpy(p->ctrl + h, payload, len);
    p->ctrl_len     = (uint32_t)h + len;
    p->ctrl_off     = 0;
    p->ctrl_since   = now;
    p->ctrl_pending = 1;
}

uint8_t ws_out_ctrl_stage(ws_out_t *o, uint8_t opcode, const uint8_t *payload,
                          uint32_t len, uint32_t now) {
    ws_out_private_t *p = P(o);
    if(len > WS_OUT_CTRL_PAYLOAD_MAX || (payload == NULL && len)) return 0;
    if(opcode == 0x8) p->closing = 1;
    if(p->ctrl_pending && p->ctrl_off) {
        /* начатый кадр не трогаем; CLOSE отвечать обязательно — после него */
        if(opcode == 0x8) p->close_after = 1;
        return 1;
    }
    ctrl_set(p, opcode, payload, len, now);
    return 1;
}

ws_out_ctrl_result_t ws_out_ctrl_flush(ws_out_t *o, ws_out_write_t write, void *ctx,
                                       uint32_t now, uint32_t dead_ticks) {
    ws_out_private_t *p = P(o);
    uint8_t boundary = ws_out_at_boundary(o);
    if(!p->ctrl_pending || !boundary) return WS_OUT_CTRL_IDLE;

    int rc = write(ctx, p->ctrl + p->ctrl_off, p->ctrl_len - p->ctrl_off);
    if(rc < 0) return WS_OUT_CTRL_DEAD;
    if(rc > 0) {
        p->ctrl_off  += (uint32_t)rc;
        p->ctrl_since = now;
    } else if((uint32_t)(now - p->ctrl_since) > dead_ticks) {
        return WS_OUT_CTRL_DEAD;                   /* клиент не принимает */
    }
    if(p->ctrl_off >= p->ctrl_len) {
        p->ctrl_pending = 0;
        p->ctrl_off     = 0;
        if(p->close_after) {                       /* CLOSE ждал конца кадра */
            p->close_after = 0;
            ctrl_set(p, 0x8, NULL, 0, now);
        }
    }
    return p->ctrl_pending ? WS_OUT_CTRL_BLOCKS : WS_OUT_CTRL_IDLE;
}
