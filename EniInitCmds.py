import argparse
import xml.etree.ElementTree as ET

STARTUP_TRANSITIONS = ('II', 'IP', 'PS', 'SO')

CMD_NAMES = {
    0: 'NOP',
    1: 'APRD', 2: 'APWR', 3: 'APRW',
    4: 'FPRD', 5: 'FPWR', 6: 'FPRW',
    7: 'BRD',  8: 'BWR',  9: 'BRW',
    10: 'LRD', 11: 'LWR', 12: 'LRW',
    13: 'ARMW', 14: 'FRMW',
}

# Common EtherCAT Slave Controller (ESC) Register Addresses (ETG.1000)
ESC_REGISTERS = {
    0x0000: 'ESC Type',
    0x0002: 'ESC Revision',
    0x0004: 'ESC Build',
    0x0010: 'Configured Station Address',
    0x0012: 'Configured Station Alias',
    0x0100: 'DL Control',
    0x0110: 'DL Status',
    0x0120: 'AL Control',
    0x0130: 'AL Status',
    0x0134: 'AL Status Code',
    0x0200: 'ECAT Event Mask',
    0x0300: 'RX Error Counter',
    0x0400: 'Watchdog Divider',
    0x0410: 'PDI Watchdog Time',
    0x0420: 'SM Watchdog Time',
    0x0500: 'EEPROM Config',
    0x0502: 'EEPROM Control/Status',
    0x0504: 'EEPROM Address',
    0x0508: 'EEPROM Data',
    0x0900: 'DC Receive Time Port 0',
    0x0910: 'DC System Time',
    0x092C: 'DC System Time Offset',
    0x0930: 'DC System Time Delay',
    0x0980: 'DC Cyclic Unit Control',
    0x0981: 'DC Activation',
    0x0990: 'DC Start Time Cyclic Op',
    0x09A0: 'DC Cycle Time Sync0',
    0x09A4: 'DC Cycle Time Sync1',
}


def decode_ado(ado):
    """Translates an ESC register offset (Ado) into a human-readable name."""
    if ado is None:
        return ""
    if ado in ESC_REGISTERS:
        return f"0x{ado:04X} ({ESC_REGISTERS[ado]})"
    # FMMU 0..15 (16 bytes each, starting at 0x0600)
    if 0x0600 <= ado <= 0x06FF:
        fmmu_idx = (ado - 0x0600) // 16
        return f"0x{ado:04X} (FMMU {fmmu_idx})"
    # SyncManager 0..15 (8 bytes each, starting at 0x0800)
    if 0x0800 <= ado <= 0x087F:
        sm_idx = (ado - 0x0800) // 8
        return f"0x{ado:04X} (SyncManager {sm_idx})"
    return f"0x{ado:04X}"


def get_initcmds(initcmd_elements, source_name):
    cmds = []
    int_fields = {'Cmd', 'Adp', 'Ado', 'Addr', 'DataLength', 'Cnt', 'Retries', 'Index', 'SubIndex', 'CCS'}
    bool_fields = {'BeforeSlave', 'RequiresLinkStatus', 'CompleteAccess'}

    for cmd in initcmd_elements:
        cmd_dict = {
            'Source': source_name,
            'Transition': [t.text.strip() for t in cmd.findall('Transition') if t.text],
            'BeforeSlave': False,
        }

        for child in cmd:
            tag = child.tag
            if tag == 'Transition':
                continue
            if tag == 'Validate':
                cmd_dict['Validate'] = {
                    v.tag: int(v.text) if v.tag == 'Timeout' else v.text.strip()
                    for v in child if v.text
                }
            else:
                val = child.text.strip() if child.text else None
                if val is not None:
                    if tag in int_fields:
                        val = int(val)
                    elif tag in bool_fields:
                        val = val.lower() in ('true', '1')
                cmd_dict[tag] = val

        cmds.append(cmd_dict)
    return cmds


def get_cyclic_frames(root):
    """Extracts Config/Cyclic/Frame datagrams (LRD/LWR/LRW process data)."""
    frames = []
    for f_idx, frame in enumerate(root.findall('Config/Cyclic/Frame')):
        datagrams = []
        for cmd in frame.findall('Cmd'):
            d = {
                'Cmd': int(cmd.findtext('Cmd', 0)),
                'Addr': int(cmd.findtext('Addr', 0)),
                'DataLength': int(cmd.findtext('DataLength', 0)),
                'Cnt': int(cmd.findtext('Cnt', 0)),
                'Comment': (cmd.findtext('Comment') or '').strip(),
                'InputOffs': cmd.findtext('InputOffs'),
                'OutputOffs': cmd.findtext('OutputOffs'),
            }
            datagrams.append(d)
        frames.append({'FrameIndex': f_idx, 'Datagrams': datagrams})
    return frames


def build_startup_sequence(eni_path):
    root = ET.parse(eni_path).getroot()

    # 1. Master InitCmds
    master_cmds = get_initcmds(root.findall('Config/Master/InitCmds/InitCmd'), 'Master')

    # 2. Slave InitCmds (ESC registers + CoE SDOs) in bus order
    slave_cmds = []
    for idx, slave in enumerate(root.findall('Config/Slave')):
        name_el = slave.find('Info/Name')
        phys_el = slave.find('Info/PhysAddr')
        name = name_el.text.strip() if name_el is not None and name_el.text else 'Unknown'
        phys = phys_el.text.strip() if phys_el is not None and phys_el.text else 'N/A'
        label = f"Slave {idx} ({name}, {phys})"

        slave_cmds.extend(get_initcmds(slave.findall('InitCmds/InitCmd'), label))
        slave_cmds.extend(get_initcmds(slave.findall('Mailbox/CoE/InitCmds/InitCmd'), f"{label} [CoE]"))

    # 3. Group by transition
    timeline = {}
    for trans in STARTUP_TRANSITIONS:
        before_master = [c for c in master_cmds if trans in c['Transition'] and c['BeforeSlave']]
        per_slave     = [c for c in slave_cmds  if trans in c['Transition']]
        after_master  = [c for c in master_cmds if trans in c['Transition'] and not c['BeforeSlave']]
        timeline[trans] = before_master + per_slave + after_master

    # 4. Cyclic Process Data Frames
    cyclic_frames = get_cyclic_frames(root)

    return timeline, cyclic_frames


# --- Run and Display ---
parser = argparse.ArgumentParser(description='Extract object directory from EtherCAT ESI file as declarations in a C++ header')
parser.add_argument('input_filename', help='path of ENI file')
args = parser.parse_args()
timeline, cyclic_frames = build_startup_sequence(args.input_filename)

for trans, cmds in timeline.items():
    print(f"\n================ TRANSITION: {trans} ({len(cmds)} commands) ================")
    for step, c in enumerate(cmds, 1):
        if 'Cmd' in c:
            cmd_str = CMD_NAMES.get(c['Cmd'], f"Cmd={c['Cmd']}")
            addr_str = f"Adp={c['Adp']} " if 'Adp' in c else ""
            ado_str = f"Ado={decode_ado(c.get('Ado'))} " if 'Ado' in c else ""
        else:
            # CoE SDO command
            cmd_str = f"CoE SDO 0x{c.get('Index', 0):04X}:{c.get('SubIndex', 0):02X}"
            addr_str = ""
            ado_str = ""

        val_str = f" [Validate: {c['Validate'].get('Data')}]" if 'Validate' in c else ""
        comment = f" -- {c['Comment']}" if c.get('Comment') else ""
        print(f"{step:02d}. [{c['Source']}] {cmd_str} {addr_str}{ado_str}Data={c.get('Data')}{val_str}{comment}")

print(f"\n================ CYCLIC FRAMES (Active in PS / SO: {len(cyclic_frames)} frames) ================")
for frame in cyclic_frames:
    print(f"\nCyclic Frame #{frame['FrameIndex']}:")
    for d_idx, d in enumerate(frame['Datagrams'], 1):
        cmd_str = CMD_NAMES.get(d['Cmd'], f"Cmd={d['Cmd']}")
        comment = f" -- {d['Comment']}" if d['Comment'] else ""
        print(
            f"  {d_idx:02d}. {cmd_str} LogicalAddr=0x{d['Addr']:08X} "
            f"Len={d['DataLength']}B ExpectedWKC={d['Cnt']}{comment}"
        )
