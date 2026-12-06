"""Export Demucs htdemucs_6s (MIT, github.com/facebookresearch/demucs) to ONNX for gp_export/separate.py.
Dev machine only, in a throwaway environment with torch (the app itself never needs torch):

    uv run --python 3.11 --with demucs==4.1.0 --with onnx --with torch python packaging/export_demucs.py gp_export/models/htdemucs_6s.onnx

The STFT/iSTFT (complex ops ONNX lacks) stay out of the graph: separate.Separator does them in numpy.
"""
import sys, json
import torch
from einops import rearrange
from demucs.pretrained import get_model

bag = get_model("htdemucs_6s")
m = bag.models[0].eval()
L = int(m.segment * m.samplerate)
print("sources", m.sources, "sr", m.samplerate, "segment", m.segment, "L", L, "nfft", m.nfft, "hop", m.hop_length,
      "cac", m.cac, "weights", getattr(bag, "weights", None))


class Core(torch.nn.Module):
    def __init__(self, m):
        super().__init__()
        self.m = m

    def forward(self, mix, mag):
        self = self.m
        x = mag
        B, C, Fq, T = x.shape
        mean = x.mean(dim=(1, 2, 3), keepdim=True)
        std = x.std(dim=(1, 2, 3), keepdim=True)
        x = (x - mean) / (1e-5 + std)
        xt = mix
        meant = xt.mean(dim=(1, 2), keepdim=True)
        stdt = xt.std(dim=(1, 2), keepdim=True)
        xt = (xt - meant) / (1e-5 + stdt)
        saved, saved_t, lengths, lengths_t = [], [], [], []
        for idx, encode in enumerate(self.encoder):
            lengths.append(x.shape[-1])
            inject = None
            if idx < len(self.tencoder):
                lengths_t.append(xt.shape[-1])
                tenc = self.tencoder[idx]
                xt = tenc(xt)
                if not tenc.empty:
                    saved_t.append(xt)
                else:
                    inject = xt
            x = encode(x, inject)
            if idx == 0 and self.freq_emb is not None:
                frs = torch.arange(x.shape[-2], device=x.device)
                emb = self.freq_emb(frs).t()[None, :, :, None].expand_as(x)
                x = x + self.freq_emb_scale * emb
            saved.append(x)
        if self.crosstransformer:
            if self.bottom_channels:
                b, c, f, t = x.shape
                x = rearrange(x, "b c f t-> b c (f t)")
                x = self.channel_upsampler(x)
                x = rearrange(x, "b c (f t)-> b c f t", f=f)
                xt = self.channel_upsampler_t(xt)
            x, xt = self.crosstransformer(x, xt)
            if self.bottom_channels:
                x = rearrange(x, "b c f t-> b c (f t)")
                x = self.channel_downsampler(x)
                x = rearrange(x, "b c (f t)-> b c f t", f=f)
                xt = self.channel_downsampler_t(xt)
        for idx, decode in enumerate(self.decoder):
            skip = saved.pop(-1)
            x, pre = decode(x, skip, lengths.pop(-1))
            offset = self.depth - len(self.tdecoder)
            if idx >= offset:
                tdec = self.tdecoder[idx - offset]
                length_t = lengths_t.pop(-1)
                if tdec.empty:
                    pre = pre[:, :, 0]
                    xt, _ = tdec(pre, None, length_t)
                else:
                    skip = saved_t.pop(-1)
                    xt, _ = tdec(xt, skip, length_t)
        S = len(self.sources)
        x = x.view(B, S, -1, Fq, T)
        x = x * std[:, None] + mean[:, None]
        xt = xt.view(B, S, -1, mix.shape[-1])
        xt = xt * stdt[:, None] + meant[:, None]
        return x, xt


core = Core(m).eval()
mix = torch.randn(1, 2, L)
z = m._spec(mix)
mag = m._magnitude(z)
with torch.no_grad():
    x, xt = core(mix, mag)
    # reference: the full model on the same input
    ref = m(mix)
    out = m._ispec(m._mask(z, x), L) + xt
    print("core vs model max diff", float((out - ref).abs().max()))
out_path = sys.argv[1]
kw = {}
try:
    torch.onnx.export(core, (mix, mag), out_path, input_names=["mix", "spec"], output_names=["spec_out", "wave_out"],
                      opset_version=17, dynamo=False)
except TypeError:
    torch.onnx.export(core, (mix, mag), out_path, input_names=["mix", "spec"], output_names=["spec_out", "wave_out"],
                      opset_version=17)
json.dump({"sources": list(m.sources), "samplerate": m.samplerate, "segment_samples": L, "nfft": m.nfft,
           "hop": m.hop_length}, open(out_path + ".json", "w"))
print("exported", out_path)
