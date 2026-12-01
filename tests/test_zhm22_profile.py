import unittest

from tools.zhm22_profile import POLL_BLOCKS, PROFILE, decode_zhm22, validate_write


def zero_blocks():
    return {start: [0] * count for start, count in POLL_BLOCKS}


class Zhm22ProfileTests(unittest.TestCase):
    def test_declared_poll_blocks_match_protocol(self):
        self.assertEqual(POLL_BLOCKS, ((0x1100, 57), (0x1200, 8), (0x1400, 14), (0x2200, 59), (0x5000, 3)))

    def test_module_one_and_eight_address_and_scaling(self):
        blocks = zero_blocks()
        blocks[0x1100][1] = 5400
        blocks[0x1100][56] = 5630
        blocks[0x1200][7] = 0b101
        result = decode_zhm22(blocks)
        self.assertEqual(result["modules"][0]["fields"][0]["address"], 0x1101)
        self.assertEqual(result["modules"][0]["fields"][0]["value"], 540.0)
        self.assertEqual(result["modules"][7]["fields"][6]["address"], 0x1138)
        self.assertEqual(result["modules"][7]["fields"][6]["value"], 563.0)
        self.assertTrue(result["modules"][7]["status"]["communication_fault"])
        self.assertTrue(result["modules"][7]["status"]["on"])

    def test_alarm_bit_labels_and_reserved_registers(self):
        blocks = zero_blocks()
        blocks[0x1400][1] = (1 << 0) | (1 << 11)
        blocks[0x1400][2] = (1 << 6) | (1 << 8)
        blocks[0x1400][6] = 17
        result = decode_zhm22(blocks)
        alarm = result["alarms"]["branch_overcurrent"]
        self.assertEqual([bit["bit"] for bit in alarm["active_bits"]], [0, 11])
        comm = result["alarms"]["communication_faults"]["active_bits"]
        self.assertEqual([bit["name"] for bit in comm], ["调压模块", "温度预留"])
        self.assertEqual(result["alarms"]["reserved"]["raw_values"], [17, 0, 0, 0, 0, 0, 0])

    def test_dc_values_branch_ends_and_energy_example(self):
        blocks = zero_blocks()
        blocks[0x2200][1] = 5401
        blocks[0x2200][9] = 41
        blocks[0x2200][10] = 9985
        blocks[0x2200][13] = 1
        blocks[0x2200][14] = 2345
        blocks[0x2200][58] = 67
        result = decode_zhm22(blocks)
        self.assertEqual(result["dc"]["bus_voltage"]["value"], 540.1)
        self.assertEqual(result["dc"]["total_energy"]["value"], 41998.5)
        self.assertEqual(result["branches"][0]["fields"][2]["value"], 1234.5)
        self.assertEqual(result["branches"][11]["fields"][2]["address"], 0x2239)
        self.assertEqual(result["branches"][11]["fields"][2]["value"], 6.7)

    def test_three_fc06_settings_accept_valid_and_reject_out_of_range(self):
        self.assertEqual(validate_write(0x5000, 5400)["value"], 540.0)
        self.assertEqual(validate_write(0x5001, 1)["label"], "B路")
        self.assertEqual(validate_write(0x5002, 2)["label"], "手动B路")
        for address, value in ((0x5000, 5399), (0x5000, 5941), (0x5001, 2), (0x5002, 3)):
            with self.subTest(address=address, value=value), self.assertRaises(ValueError):
                validate_write(address, value)
        with self.assertRaises(ValueError):
            validate_write(0x2201, 5400)

    def test_reject_missing_malformed_and_non_uint16_blocks(self):
        blocks = zero_blocks()
        del blocks[0x1200]
        with self.assertRaisesRegex(ValueError, "缺少"):
            decode_zhm22(blocks)
        blocks = zero_blocks()
        blocks[0x1100].pop()
        with self.assertRaisesRegex(ValueError, "应有"):
            decode_zhm22(blocks)
        blocks = zero_blocks()
        blocks[0x1100][0] = 65536
        with self.assertRaisesRegex(ValueError, "UINT16"):
            decode_zhm22(blocks)


if __name__ == "__main__":
    unittest.main()
