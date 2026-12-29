# Auto Operation

<img width="2288" height="1088" alt="auto_operation_examples" src="https://github.com/user-attachments/assets/8d78547f-298a-443e-97ec-c2fb63c45533" />

Solid operations on loose geometry in IngeTrazo, without needing a
group or component. In the illustration the reference solids stay in
the same position in all three operations, shown dashed where they


are not part of the result. The colours follow the operation: in
Subtract the wall of the hole is orange, the colour of the cutting
cylinder, and in Intersect the top face of the cylinder segment is
teal, the colour of the box that cut it, while its side stays
orange.

Tested on IngeTrazo 0.6.6.

## Use

Open **Extensions > Auto Operation...**.

1. Draw two closed loose solids that intersect.
2. Select faces or edges of the solids in the window - one face or
   one edge of each solid is enough - and click **Detect solids**.
   Only the selected solids are detected and listed, each with its
   face count, volume and centre. Solids that are not selected are
   not listed.
3. To change the list, select other solids and click
   **Add selected solids** to accumulate them in the list without
   losing the ones already there, or **Remove selected solids** to
   take the selected solids out of it. With nothing selected in the
   window, Remove takes out the highlighted row of the list.
   **Detect solids** replaces the list with the solids selected at
   that moment.
4. Choose **Solid A** and **Solid B**. An isolated preview of each
   selected solid appears in the panel, with its name and volume
   above the preview, shaded in its own colour. Clicking a row in
   the solids list puts that solid in A.
5. Choose **Operation**: **Union**, **Subtract** (A - B) or
   **Intersect**. For Subtract, A is the solid that stays and B is
   the solid that cuts; **Swap A/B** exchanges the two with one
   click and updates the previews.
6. Click **Execute operation**. The two loose solids are replaced by
   the result in one undo step: **Ctrl+Z** restores the two solids
   and **Ctrl+Y** reapplies the result.

## Result

The result is one clean manifold surface: internal faces, duplicated
coplanar faces and residual edges from the operands are removed, and
vertices are welded. A face pierced by the other solid is rebuilt as
two clean halves around the opening, with no shattered fragments, no
internal disc and no leftover wireframe inside the solid.

Colours and materials are preserved: every result face keeps the
style of the face it came from, cut caps take the style of the solid
that made the cut, and faces of different styles never merge. In a
subtraction the wall of the hole keeps the colour of the cutting
solid and the pierced face keeps the colour of the solid that stays;
in an intersection the cap faces take the colour of the solid whose
plane made the cut.

## Notes

- The solver handles convex polyhedra exactly by half-space clipping.
- Non-convex solids are refused with a status message instead of
  being silently approximated.
- Group and component geometry is not operated on; the operands are
  closed solids in the loose mesh.
- Texture attributes are carried over; texture coordinates are not
  remapped.

## License

GPL-3.0-or-later.

