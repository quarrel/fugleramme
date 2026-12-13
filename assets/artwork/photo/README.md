# Photo artwork

Photo ships finished transparent WebP files. The frame needs neither a segmentation model nor a connection to a photo service. Each photograph has [its own credit and terms](ATTRIBUTION.md).

## Try it without a detector

From the repository root with [uv](https://docs.astral.sh/uv/) installed, render four specific plates.

```sh
birds=assets/artwork/photo/birds
uv run tools/preview_plates.py /tmp/photo-preview \
  "$birds/gymnorhina-tibicen-3.webp" "$birds/anas-platyrhynchos-4.webp" \
  "$birds/malurus-cyaneus-2.webp" "$birds/cacatua-galerita-3.webp"
```

Open `/tmp/photo-preview/web.png` and `panel.png` for the paper and dithered views. Change the magpie to `gymnorhina-tibicen-2.webp` to see it flying. Specifying files bypasses the daily choice of variant. On a running frame, select **Display → Artwork → Photo**. Only species in this folder can appear.

## Make a cut-out

1. Choose a photograph with a clear silhouette and room around the tips of the wings and tail. Check the licence on the individual photo, including permission to adapt and redistribute it. Record the photographer, original page, exact licence version and terms URL. The [contribution rules](../../../CONTRIBUTING.md#artwork) apply.
2. Open the largest available original in its correct orientation. Add a transparency mask. Paint white to keep the bird and black to remove the background. A local segmentation model such as IS-Net can supply the first mask. Use the source photograph for the colour layer. No generated feathers, perches or backgrounds.
3. At full size, check the bill, feet, gaps between feathers and spaces between legs. Keep the support under the toes. Fade a branch along its length. For grass, keep the contact area opaque, then let individual blades extend into the fade. Protect the bird on a separate mask and combine the masks by taking the higher opacity at each pixel. For a wash of water or sky, use a broad oval fade centred on the bird. Let the original background fade to transparent before it reaches the frame edges. Check for straight bands of colour above the wings and beside the tail at collage size.
4. Check the result against pale paper at full size and at collage size. Skip the Classic paper halo. A dark line on white plumage often means the edge pixels still contain background colour. Compare them with the original and with feathers a few pixels inside. Lower opacity just along the contaminated edge. Leave true markings, fine plumes and toes alone. If this breaks a feather tip, restore the mask there.
5. Export a transparent PNG. For new photos, aim for 800 px or more along the longer side of the bird's box, with a minimum of 600 px after trimming and import. The importer caps the whole image at 1200 px. Measure the bird separately so a wide wash or long perch cannot make a small source pass.
6. Check the finished photo in Spotlight at 1920 × 1080 with no frame margin. The bird's box can reach 648 px and the whole cutout can reach 756 px along its longer side. As a rule, choose a source that needs no enlargement.
7. Judge focus at that size even when the photo meets both limits. Look for clear detail around the eye, bill and head. Blurred wings can convey motion. Make an exception to the size limits only after looking at the result in Spotlight. Note what makes the photo worth keeping, such as unusually crisp detail or a strong sense of movement.

The finished cut-outs are reproducible inputs to the renderer. The original downloads, intermediate masks and manual selections are not in this repository. Expect another cut of the same source to differ.

## File the photograph

For example, to practise with [Pierre Tellier's magpie](https://www.inaturalist.org/photos/445200983), save your cut as `bird.png` and run this from the repository root.

```sh
uv run tools/add_bird.py bird.png --style photo --species "Gymnorhina tibicen" \
  --source "Pierre Tellier" --url https://www.inaturalist.org/photos/445200983 \
  --no-detect --dry-run
```

Confirm the species in the picker. A dry run prints the next filename without writing it. This photograph already ships as variant 3. For a new photograph, substitute its details and omit `--dry-run`. Save the bird box in the browser editor. The tool supplies the filename, WebP, source and URL. Complete that file's entry in [manifest.json](manifest.json) by hand. For example, the existing magpie has this record.

```json
{
  "birds/gymnorhina-tibicen-3.webp": {
    "source": "Pierre Tellier",
    "url": "https://www.inaturalist.org/photos/445200983",
    "pose": "ground",
    "medium": "photo",
    "licence": "CC BY 4.0",
    "licence_url": "https://creativecommons.org/licenses/by/4.0/",
    "direction": "left"
  }
}
```

- `medium` selects direct compositing and extra space around the cut-out.
- Use `ground`, `branch`, `flight` or `water` for the visible pose. A bird gripping a branch with its wings open is on a branch. Pose describes the image. The daily picker and the Spiral and Voids layouts do not assign positions by pose.
- Record `left`, `right` or `forward` as seen in the unmirrored cut-out. The collage starts with a stable mirror choice per species. If the centre of a bird's footprint falls in the outer fifth on either side of the flock, the frame tries to turn it inward. It keeps the original placement if the reflected shape or label would collide. This adjustment skips the spotlight bird. A `forward` bird stays unmirrored.

Add a row to [ATTRIBUTION.md](ATTRIBUTION.md) linking the file, photographer and licence. Copy the source name exactly, including case and punctuation, inside backticks. Check any additional attribution requirements on the source page.

## Compare poses

Reopen a saved box with `uv run tools/bird_box.py assets/artwork/photo/birds/gymnorhina-tibicen-3.webp`. The box controls scale and centre. It does not crop the image. Exclude scenery and keep the box centred on the bird.

For a side view, compare bill tip to tail tip, excluding trailing feet. For two similar head angles of the same species, compare eye to bill tip. A bird flying towards the camera foreshortens that distance. Check its spread wings instead. Hidden landmarks are a reason to judge by eye.

The grounded magpie's [geometry](geometry.json) records a trimmed image of 1200 × 1073 px. Its box spans about 1000 px horizontally and 901 px vertically. The renderer therefore gives the plate 1200 / 1000 = 1.2 times the bird's nominal size.

To compare poses, divide the eye-to-bill distance by the longer side of each box. Measure in pixels on the trimmed, unmirrored WebP, starting at the top left. For example, these two Australian Magpies have similar head angles.

| Plate | Eye centre | Bill tip | Distance / box span |
| --- | --- | --- | --- |
| [On the rail](birds/gymnorhina-tibicen.webp) | (212, 64) | (444, 64) | 232 / 1105 ≈ 0.21 |
| [On grass](birds/gymnorhina-tibicen-3.webp) | (264, 52) | (52, 40) | 212 / 1000 ≈ 0.21 |

Only the box and crop dimensions go into `geometry.json`. The landmarks guide the editor. The frame handles size differences between species separately using compressed body mass.

After a recut, check the box again, even if the dimensions stayed the same. Restart the preview to pick up changes. Use `tools/preview_plates.py` with the saved file and other birds. The importer's `--preview` applies the Classic halo.

Run `uv run pytest -q tests/test_artwork_names.py` and check the photo, manifest, geometry and credits together.
