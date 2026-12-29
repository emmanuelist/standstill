"""Puts hold.rs into a tree of virtax: python3 apply.py TREE. Fails if the source is not as expected."""
import pathlib
import shutil
import sys

folder = pathlib.Path(sys.argv[1]) / "worker/vmm/src/vm"


def put(name, *changes):
    text = (folder / name).read_text()
    for old, new in changes:
        if text.count(old) != 1:
            sys.exit(f"expected once in {name}, found {text.count(old)} times:\n{old}")
        text = text.replace(old, new)
    (folder / name).write_text(text)


put("vcpu.rs",
    ("use super::Ending;\n", '#[path = "hold.rs"]\npub mod hold;\n\nuse super::Ending;\n'),
    ("        Ok(Self {\n            gate,\n            running,\n",
     "        hold::listen(\n            running\n                .iter()\n"
     "                .map(|processor| processor.thread.as_pthread_t())\n                .collect(),\n        );\n"
     "        Ok(Self {\n            gate,\n            running,\n"),
    ('        Ok(other) => tracing::debug!(exit = ?other, "unhandled exit"),\n',
     "        Ok(VcpuExit::Debug(debug)) => {\n            let (kind, at) = (debug.exception, debug.pc);\n"
     "            hold::stopped(id, vcpu, kind, at);\n        }\n"
     '        Ok(other) => tracing::debug!(exit = ?other, "unhandled exit"),\n'),
    ("        buses.psci.before_run(id, &vcpu);\n        match step(id, &mut vcpu, buses) {",
     "        buses.psci.before_run(id, &vcpu);\n        hold::before_run(id, &vcpu);\n        match step(id, &mut vcpu, buses) {"))
put("mod.rs",
    ("        let processors = Processors::start(gate, vcpus, buses.clone(), endings)?;\n",
     "        vcpu::hold::memory(guest.clone());\n"
     "        let processors = Processors::start(gate, vcpus, buses.clone(), endings)?;\n"))
shutil.copy(pathlib.Path(__file__).parent / "hold.rs", folder / "hold.rs")
print("applied")
