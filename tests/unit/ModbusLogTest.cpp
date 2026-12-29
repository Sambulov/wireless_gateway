extern "C" {
#include "modbus_log.h"
}
#include "system_stub.h"

#include "CppUTest/TestHarness.h"

#include <string.h>
#include <initializer_list>
#include <vector>

TEST_GROUP(ModbusLog) {
    modbus_log_t log;

    void setup() {
        system_stub_reset();
        modbus_log_init(&log, 2);
    }
    void teardown() { system_stub_reset(); }

    static modbus_frame_t frame(uint8_t address, uint8_t function, uint8_t length = 0) {
        modbus_frame_t f = {};
        f.ucAddr = address;
        f.ucFunc = function;
        f.ucLengthCode = length;
        return f;
    }
    void request(uint8_t function = 3, uint16_t count = 2, uint8_t address = 1) {
        modbus_frame_t f = frame(address, function);
        f.usRegAddr = 10;
        f.usRegValueCount = count;
        modbus_log_request(&log, &f, 500);
    }
    void receive(std::initializer_list<uint8_t> bytes, uint8_t end = 1) {
        std::vector<uint8_t> v(bytes);
        modbus_log_received(&log, v.data(), v.size(), end);
    }
    void result(uint8_t address, uint8_t function, uint8_t length) {
        modbus_frame_t f = frame(address, function, length);
        modbus_log_result(&log, &f);
    }
    void timeout() { result(1, 0x83, 0x0B); }
    void good_exchange() {
        request();
        result(1, 3, 4);
    }
};

TEST(ModbusLog, RequestNotSent) {
    request();
    result(1, 0x83, 0x0A);
    STRCMP_EQUAL("W uart2: запрос прибору 1 не ушёл в линию, FN3\n", system_stub_log_text());
}

TEST(ModbusLog, CutReply) {
    request();
    receive({ 0x01, 0x03, 0x04, 0x00, 0x2A });
    timeout();
    STRCMP_EQUAL("W uart2: ответ прибора 1 оборван, ждали 9 Б, FN3, принято 5 Б: 01 03 04 00 2A\n",
                 system_stub_log_text());
}

TEST(ModbusLog, ReplyInTwoEventsOfOneFrameIsNotTorn) {
    request();
    receive({ 0x01, 0x03, 0x04, 0x00 }, 0);
    receive({ 0x2A });
    timeout();
    STRCMP_CONTAINS("оборван, ждали 9 Б", system_stub_log_text());
}

TEST(ModbusLog, TornReply) {
    request();
    receive({ 0x01, 0x03, 0x04, 0x00 });
    receive({ 0x2A, 0x00, 0x01, 0x11, 0x22 });
    timeout();
    STRCMP_CONTAINS("разорван паузой, частей 2", system_stub_log_text());
}

TEST(ModbusLog, ExtraBytesAndOnlyTheHeadIsShown) {
    request();
    receive({ 0x01, 0x03, 0x04, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10 });
    timeout();
    STRCMP_EQUAL("W uart2: ответ прибора 1 лишние байты, ждали 9 Б, FN3, принято 13 Б: "
                 "01 03 04 01 02 03 04 05 06 07 08 09\n", system_stub_log_text());
}

TEST(ModbusLog, GarbageReply) {
    request();
    receive({ 0xFF });
    timeout();
    STRCMP_EQUAL("W uart2: ответ прибора 1 не разобран, FN3, принято 1 Б: FF\n", system_stub_log_text());
}

TEST(ModbusLog, DeviceRefusal) {
    request();
    receive({ 0x01, 0x83, 0x02, 0xC0, 0xF1 });
    result(1, 0x83, 2);
    STRCMP_EQUAL("W uart2: прибор 1 отказал, FN3, регистр 10, количество 2: код 2, нет такого регистра\n",
                 system_stub_log_text());
}

TEST(ModbusLog, BrokenRefusalIsNotTakenForRefusal) {
    request();
    receive({ 0x01, 0x83, 0x02, 0xC0, 0xF2 });
    timeout();
    STRCMP_CONTAINS("не сошлась CRC", system_stub_log_text());
}

TEST(ModbusLog, ForeignReplies) {
    request();
    result(2, 3, 4);
    STRCMP_EQUAL("W uart2: чужой ответ: ждали прибор 1 FN3 4 Б, пришёл 2 FN3 4 Б\n", system_stub_log_text());
    system_stub_log_clear();
    system_stub_advance_time(LOG_LIMIT_PERIOD_MS);
    request();
    result(1, 3, 2);
    STRCMP_CONTAINS("ждали прибор 1 FN3 4 Б, пришёл 1 FN3 2 Б", system_stub_log_text());
}

TEST(ModbusLog, CoilAndWriteRepliesAreAccepted) {
    request(1, 9);
    result(1, 1, 2);
    request(6, 500);
    result(1, 6, 0);
    STRCMP_EQUAL("", system_stub_log_text());
}

TEST(ModbusLog, RepeatsAreCountedAndRecoveryIsLogged) {
    for (int i = 0; i < 10; i++) {
        request();
        timeout();
        system_stub_advance_time(500);
    }
    STRCMP_EQUAL("W uart2: прибор 1 молчит 500 мс, FN3, регистр 10\n", system_stub_log_text());
    system_stub_log_clear();
    request();
    timeout();
    good_exchange();
    good_exchange();
    STRCMP_EQUAL("W uart2: прибор 1 молчит 500 мс, FN3, регистр 10 (и ещё 9 раз)\n"
                 "I uart2: прибор 1 снова отвечает, перед этим ошибок подряд 11\n", system_stub_log_text());
}

TEST(ModbusLog, DifferentFaultsDoNotHideEachOther) {
    request();
    timeout();
    request();
    result(1, 0x83, 0x0A);
    STRCMP_CONTAINS("молчит", system_stub_log_text());
    STRCMP_CONTAINS("не ушёл", system_stub_log_text());
}

TEST(ModbusLog, SummaryOncePerMinuteOfTraffic) {
    good_exchange();
    request();
    timeout();
    system_stub_log_clear();
    system_stub_advance_time(MODBUS_LOG_SUMMARY_MS - 1);
    request();
    STRCMP_EQUAL("", system_stub_log_text());
    system_stub_advance_time(1);
    request();
    STRCMP_EQUAL("I uart2: за 60 с запросов 3, ошибок 1\n", system_stub_log_text());
}

TEST(ModbusLog, BytesWithoutRequestAreIgnored) {
    receive({ 1, 2, 3 });
    request();
    timeout();
    STRCMP_CONTAINS("молчит", system_stub_log_text());
}

TEST(ModbusLog, RefusalAfterNoiseIsStillRefusal) {
    request();
    receive({ 0x00 });
    receive({ 0x01, 0x83, 0x02, 0xC0, 0xF1 });
    result(1, 0x83, 2);
    STRCMP_CONTAINS("отказал", system_stub_log_text());
    STRCMP_CONTAINS("код 2", system_stub_log_text());
}

TEST(ModbusLog, GatewayCodesFromDeviceAreRefusals) {
    request();
    receive({ 0x01, 0x83, 0x0B, 0x00, 0xF7 });
    timeout();
    STRCMP_CONTAINS("код 11", system_stub_log_text());
}

TEST(ModbusLog, DevicesOnOnePortAreCountedApart) {
    for (int i = 0; i < 3; i++) {
        request();
        timeout();
        request(3, 2, 2);
        result(2, 3, 4);
        system_stub_advance_time(LOG_LIMIT_PERIOD_MS);
    }
    CHECK(strstr(system_stub_log_text(), "прибор 2") == NULL);
    system_stub_log_clear();
    request(3, 2, 2);
    result(2, 0x83, 0x0B);
    STRCMP_EQUAL("W uart2: прибор 2 молчит 500 мс, FN3, регистр 10\n", system_stub_log_text());
}

TEST(ModbusLog, MoreDevicesThanPlacesStillLogged) {
    for (int address = 1; address <= MODBUS_LOG_DEVICES + 2; address++) {
        system_stub_log_clear();
        request(3, 2, (uint8_t)address);
        result((uint8_t)address, 0x83, 0x0B);
        if (address <= MODBUS_LOG_DEVICES + 1)
            STRCMP_CONTAINS("молчит", system_stub_log_text());
        else
            STRCMP_EQUAL("", system_stub_log_text());
    }
}

TEST(ModbusLog, ScanOfDeadAddressesDoesNotFlood) {
    uint32_t before = system_stub_log_w_count();
    for (int address = 1; address <= 247; address++) {
        request(3, 2, (uint8_t)address);
        result((uint8_t)address, 0x83, 0x0B);
        system_stub_advance_time(100);
    }
    CHECK(system_stub_log_w_count() - before <= MODBUS_LOG_DEVICES + 1 + 247 * 100 / LOG_LIMIT_PERIOD_MS);
    STRCMP_CONTAINS("раз у других приборов", system_stub_log_text());
}
