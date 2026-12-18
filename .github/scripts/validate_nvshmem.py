"""Allocate a symmetric memory tensor with the NVSHMEM backend.

Run with torchrun. Catches a torch wheel that pins an nvidia-nvshmem wheel older than
the NVSHMEM it was built against: NVSHMEM init then aborts the process with
"NVSHMEM device library version (X) does not match with NVSHMEM host library version (Y)".
See https://github.com/pytorch/pytorch/issues/210265.
"""

import importlib.metadata as md
import os

import torch
import torch.distributed as dist
import torch.distributed._symmetric_memory as symm_mem


rank = int(os.environ["LOCAL_RANK"])
torch.cuda.set_device(rank)
dist.init_process_group("nccl", device_id=torch.device("cuda", rank))
if rank == 0:
    print(
        torch.__version__,
        torch.cuda.get_device_name(),
        "nvshmem wheel",
        md.version("nvidia-nvshmem-cu13"),
        "available",
        symm_mem.is_nvshmem_available(),
    )

symm_mem.set_backend("NVSHMEM")
# The first allocation initializes NVSHMEM, which is where the version check aborts.
t = symm_mem.empty(1024, device="cuda")
t.fill_(rank)
# rendezvous needs at least two ranks, and validation runners have one GPU.
if dist.get_world_size() > 1:
    world = dist.group.WORLD
    if world is None:
        raise AssertionError("default process group is not initialized")
    symm_mem.rendezvous(t, group=world.group_name)
torch.cuda.synchronize()
dist.barrier()
print(f"rank {rank}: OK")
dist.destroy_process_group()
