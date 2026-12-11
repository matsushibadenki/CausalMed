"""Selected-row H5AD copy without materializing retained expression matrices.
The budget bounds explicit numeric read blocks, not total process RSS: cell/QC
vectors, annotations, HDF5 compression caches and library imports remain separate.
"""

if 'index_matches' not in globals():
    from causalmed_worker.backed import (index_matches, check_referenced_donor_ids, read_research_frame, scratch_vector, LegacyFrame, H5Frame,
                                         configure_legacy_categories, string_block_rows, is_budgeted_vlen,
                                         read_bounded_vlen, projected_category_dictionary, CategoryDictionary, split_vlen_batch, VLEN_BLOCK_ROWS)
    from causalmed_worker.vlen_io import (
        copy_native_compound_tile, copy_native_vlen_attribute, vlen_byte_limit,
        with_small_metadata_caches, write_borrowed_strings,
    )


import math


class DonorExportColumn:
    """Project frozen donor mappings only for rows requested by the writer."""

    ndim = 1

    def __init__(self, donors, mappings, reviewed=False):
        import numpy as np

        self.donors = donors
        key, self.default = ('reviewed', False) if reviewed else ('canonicalId', '')
        self.values = {label: entry.get(key, self.default) for label, entry in mappings.items()}
        width = max((len(value) for value in self.values.values()), default=0) if not reviewed else 0
        self.dtype = np.dtype(bool if reviewed else f'U{max(1, width)}')

    def __getitem__(self, rows):
        import numpy as np

        return np.asarray([self.values.get(label, self.default) for label in self.donors[rows]],
                          dtype=self.dtype)


class H5adStreamCopy:
    def __init__(self, block_bytes=8 * 1024 * 1024):
        self.budget = max(1024, int(block_bytes))
        self.max_read_bytes = 0
        self.blocks = 0
        self.max_generated_bytes = 0
        self.generated_blocks = 0
        self.validated_linked_categories = set()
        self.linked_copy_sources = {}
        self.pending_linked_copies = {}

    def plan_linked_copies(self, original):
        """Find dictionary targets copied with unfiltered metadata."""
        import h5py

        frames = [original['obs']]
        embeddings = original.get('obsm')
        if isinstance(embeddings, h5py.Group):
            frames.extend(embeddings.values())
        for frame in frames:
            if not isinstance(frame, h5py.Group) or frame.attrs.get('encoding-type') != 'dataframe':
                continue
            for column in frame.values():
                if not isinstance(column, h5py.Group) or column.attrs.get('encoding-type') != 'categorical':
                    continue
                dictionary = column.get('categories')
                if not isinstance(dictionary, h5py.Group):
                    continue
                for name in ('values', 'mask'):
                    link = dictionary.get(name, getlink=True)
                    if not isinstance(link, h5py.SoftLink) or not link.path.startswith('/uns/'):
                        continue
                    node = dictionary.get(name)
                    if (not isinstance(node, h5py.Dataset) or node.file.id != original.id
                            or node.ndim != 1):
                        continue
                    string = h5py.check_string_dtype(node.dtype)
                    vlen_label = name == 'values' and string is not None and string.length is None
                    if node.dtype.kind not in 'Sbiuf' and not vlen_label:
                        continue
                    info = h5py.h5o.get_info(node.id)
                    if len(self.linked_copy_sources) < 1024:
                        self.linked_copy_sources[(info.fileno, info.addr)] = link.path

    def finish_linked_copies(self, original, result):
        """Copy any planned target that was not filled by validation."""
        for key, destination in self.pending_linked_copies.items():
            source = original[self.linked_copy_sources[key]]
            target = result[destination]
            step = string_block_rows(source.dtype, max(1, self.budget // source.dtype.itemsize))
            for start in range(0, len(source), step):
                stop = min(start + step, len(source))
                for offset, block in split_vlen_batch(start, stop, lambda a, b: self.read(source, slice(a, b))):
                    target[offset:offset + len(block)] = block
        self.pending_linked_copies.clear()

    def read(self, node, key):
        if getattr(node, 'ndim', 0) > 0 and is_budgeted_vlen(node.dtype):
            value = read_bounded_vlen(node, key, decode=False)
        else:
            value = node[key]
        self.max_read_bytes = max(self.max_read_bytes, value.nbytes)
        self.blocks += 1
        return value

    @staticmethod
    def attrs(source, target):
        for key, value in source.attrs.items():
            target.attrs[key] = value

    @staticmethod
    def write_block(target, axes, values):
        import h5py
        import numpy as np

        if is_budgeted_vlen(target.dtype) and h5py.check_string_dtype(target.dtype) is None:
            # h5py can interpret equal-length sequence elements as an extra axis.
            for index in np.ndindex(values.shape):
                destination = tuple(axis.start + offset for axis, offset in zip(axes, index))
                target[destination] = values[index]
        else:
            target[tuple(axes)] = values

    @staticmethod
    def fixed_reference_subtree(dtype):
        """Identify fields whose object values are exclusively HDF5 references."""
        import h5py

        if not dtype.hasobject or h5py.check_ref_dtype(dtype) is not None:
            return True
        if dtype.subdtype:
            return H5adStreamCopy.fixed_reference_subtree(dtype.subdtype[0])
        return bool(dtype.fields) and all(
            H5adStreamCopy.fixed_reference_subtree(dtype.fields[name][0])
            for name in dtype.names
        )

    @staticmethod
    def compound_fields(dtype, prefix=()):
        """Project leaves of nested compounds and arrays containing VLEN data."""
        if len(prefix) == 1 and dtype.hasobject and H5adStreamCopy.fixed_reference_subtree(dtype):
            yield prefix, dtype
        elif dtype.fields and (dtype.hasobject or not prefix):
            for name in dtype.names:
                yield from H5adStreamCopy.compound_fields(dtype.fields[name][0], (*prefix, name))
        elif dtype.subdtype and dtype.hasobject:
            element, shape = dtype.subdtype
            yield from H5adStreamCopy.compound_fields(element, (*prefix, shape))
        else:
            yield prefix, dtype

    @staticmethod
    def supports_compound(dtype):
        return bool(dtype.fields) and all(
            not field_dtype.hasobject or is_budgeted_vlen(field_dtype)
            or (len(path) == 1 and H5adStreamCopy.fixed_reference_subtree(field_dtype))
            for path, field_dtype in H5adStreamCopy.compound_fields(dtype)
        )

    def copy_compound(self, source, target, *, native=False):
        """Copy projected fields with one shared payload budget per tile."""
        from itertools import product
        import h5py
        import numpy as np

        fields = list(self.compound_fields(source.dtype))
        variable = {path for path, dtype in fields if is_budgeted_vlen(dtype)}

        def write_native_tile(bounds):
            try:
                copy_native_compound_tile(source, target, bounds)
            except ValueError as error:
                if str(error) != 'vlen_budget_exceeded' or all(stop - start == 1 for start, stop in bounds):
                    raise
            else:
                return
            for half in split_tile(bounds):
                write_native_tile(half)

        def split_tile(bounds):
            axis = max(range(len(bounds)), key=lambda index: bounds[index][1] - bounds[index][0])
            start, stop = bounds[axis]
            middle = (start + stop) // 2
            for half in ((start, middle), (middle, stop)):
                yield bounds[:axis] + [half] + bounds[axis + 1:]

        def write_tile(bounds):
            selection = tuple(slice(start, stop) for start, stop in bounds)
            key = selection[0] if source.ndim == 1 else selection
            records = np.empty(tuple(stop - start for start, stop in bounds), dtype=source.dtype)
            remaining = vlen_byte_limit()
            try:
                for path, dtype in fields:
                    destination = records
                    for name in path:
                        if isinstance(name, str):
                            destination = destination[name]
                    if path not in variable:
                        destination[...] = (self.read(source.fields(path[0]), key) if len(path) == 1
                                            else read_bounded_vlen(source, key, field=path))
                        continue
                    values = read_bounded_vlen(source, key, field=path, decode=False, byte_limit=remaining)
                    if destination.ndim == 0:
                        destination[()] = values
                    else:
                        destination[...] = values
                    text = h5py.check_string_dtype(dtype) is not None
                    if destination.ndim == 0:
                        remaining -= len(values) + 1 if text else values.nbytes
                    else:
                        remaining -= sum(len(value) + 1 if text else value.nbytes for value in values.flat)
                    values = None
            except ValueError as error:
                if str(error) != 'vlen_budget_exceeded' or records.size <= 1:
                    raise
            else:
                target[selection] = records
                return
            del destination, records
            for half in split_tile(bounds):
                write_tile(half)

        write = write_native_tile if native else write_tile
        if not source.ndim:
            write([])
        elif all(source.shape):
            remaining = max(1, self.budget // source.dtype.itemsize)
            if variable or native:
                remaining = min(remaining, VLEN_BLOCK_ROWS)
            steps = []
            for length in reversed(source.shape):
                step = min(length, remaining)
                steps.append(step)
                remaining //= step
            steps.reverse()
            for starts in product(*(range(0, length, step) for length, step in zip(source.shape, steps))):
                write([(start, min(start + step, length))
                            for start, step, length in zip(starts, steps, source.shape)])

    @staticmethod
    def copy_object_attrs(source, target):
        import h5py
        import numpy as np

        from contextlib import closing

        cross_file = source.file.id != target.file.id
        for name in source.attrs:
            attribute = source.attrs.get_id(name)
            ref_type = h5py.check_ref_dtype(attribute.dtype)
            if cross_file and ref_type is not None and attribute.shape is not None:
                value = np.empty(attribute.shape, dtype=attribute.dtype)
                value.fill(ref_type())
            elif (attribute.shape is not None and attribute.dtype.hasobject
                  and not attribute.get_type().detect_class(h5py.h5t.REFERENCE)):
                with_small_metadata_caches(
                    (source.file, target.file),
                    lambda: copy_native_vlen_attribute(attribute, target, name),
                )
                continue
            elif (attribute.shape and not attribute.dtype.hasobject
                  and math.prod(attribute.shape) * attribute.dtype.itemsize >= 1024 * 1024):
                # H5Aread is whole-value. Keep the transfer buffer file-backed.
                with closing(h5py.h5a.create(
                    target.id, name.encode('utf-8'), attribute.get_type(), attribute.get_space()
                )) as output:
                    buffer = scratch_vector(math.prod(attribute.shape), attribute.dtype, memory_limit=0)
                    buffer = buffer.reshape(attribute.shape)
                    attribute.read(buffer)
                    output.write(buffer)
                    del buffer
                continue
            else:
                value = source.attrs[name]
            target.attrs.create(name, value, dtype=attribute.dtype)

    def copy_object(self, source, parent, name, seen=None, *, numeric_metadata=False, validated_text=None, validate_and_write=None,
                    deferred_datasets=None):
        """Copy ordinary metadata groups and datasets without a whole-array read."""
        from itertools import product
        import h5py

        if seen is None:
            seen = {}
        info = h5py.h5o.get_info(source.id)
        address = info.addr
        if address in seen:
            parent[name] = seen[address]
            return
        if deferred_datasets is not None and address in deferred_datasets:
            validate_and_write = deferred_datasets[address]
        track_order = False
        if isinstance(source, (h5py.Group, h5py.Dataset)):
            properties = source.id.get_create_plist()
            track_order = bool(properties.get_attr_creation_order())
            if not track_order:
                for key in source.attrs:
                    attribute = source.attrs.get_id(key)
                    if attribute.shape and math.prod(attribute.shape) * attribute.dtype.itemsize >= 64 * 1024:
                        track_order = True
                        break
        if isinstance(source, h5py.Group):
            target = parent.create_group(name, track_order=track_order)
            seen[address] = target
            self.copy_object_attrs(source, target)
            if validate_and_write is not None:
                validate_and_write(target, seen)
            else:
                self.copy_object_children(source, target, seen, numeric_metadata, deferred_datasets)
                if source.attrs.get('encoding-type') == 'dataframe' and source.attrs.get('encoding-version') == '0.1.0':
                    self.bind_frame_dictionaries(source, target, seen)
            return
        if (isinstance(source, h5py.Dataset) and source.shape is not None
                and h5py.check_ref_dtype(source.dtype) is not None and source.file.id != parent.file.id):
            # Cross-file H5Ocopy without reference expansion writes null refs.
            target = parent.create_dataset(name, shape=source.shape, dtype=source.dtype, track_order=track_order)
            seen[address] = target
            self.copy_object_attrs(source, target)
            return
        if isinstance(source, h5py.Dataset) and source.shape is not None and source.dtype.fields:
            datatype = source.id.get_type()
            if (not self.supports_compound(source.dtype)
                    and datatype.detect_class(h5py.h5t.REFERENCE)
                    and (datatype.detect_class(h5py.h5t.VLEN) or any(
                        h5py.check_string_dtype(dtype) is not None and dtype.hasobject
                        for _, dtype in self.compound_fields(source.dtype)
                    ))):
                properties = h5py.h5p.create(h5py.h5p.DATASET_CREATE)
                if track_order:
                    properties.set_attr_creation_order(h5py.h5p.CRT_ORDER_TRACKED | h5py.h5p.CRT_ORDER_INDEXED)
                target = h5py.Dataset(h5py.h5d.create(
                    parent.id, name.encode(), datatype, source.id.get_space(), dcpl=properties,
                ))
                seen[address] = target
                self.copy_compound(source, target, native=True)
                self.copy_object_attrs(source, target)
                return
        if (not isinstance(source, h5py.Dataset) or source.shape is None
                or (source.dtype.fields and not self.supports_compound(source.dtype))
                or (source.dtype.hasobject and not (is_budgeted_vlen(source.dtype)
                                                    or self.supports_compound(source.dtype)))):
            source.file.copy(source, parent, name=name)
            seen[address] = parent[name]
            return

        if source.dtype.fields:
            target = parent.create_dataset(name, shape=source.shape, dtype=source.dtype,
                                           compression='gzip' if source.ndim and all(source.shape) else None, track_order=track_order)
            self.copy_compound(source, target)
        elif source.ndim == 0:
            value = (read_bounded_vlen(source, (), decode=False) if is_budgeted_vlen(source.dtype)
                     else source[()])
            target = parent.create_dataset(name, shape=(), dtype=source.dtype, track_order=track_order)
            target[()] = value
        else:
            target = parent.create_dataset(name, shape=source.shape, dtype=source.dtype, track_order=track_order,
                                           **self.array_filters(source.dtype, source.shape, numeric_metadata))
            if all(source.shape):
                if validate_and_write is not None:
                    validate_and_write(target, seen)
                elif ((key := (info.fileno, address)) in self.linked_copy_sources
                      and key not in self.pending_linked_copies):
                    self.pending_linked_copies[key] = target.name
                elif validated_text is not None:
                    target[:] = validated_text
                elif is_budgeted_vlen(source.dtype):
                    if source.ndim == 1:
                        step = min(VLEN_BLOCK_ROWS, max(1, self.budget // source.dtype.itemsize))
                        for start in range(0, len(source), step):
                            stop = min(start + step, len(source))
                            for offset, values in split_vlen_batch(
                                start, stop, lambda a, b: self.read(source, slice(a, b))
                            ):
                                self.write_block(target, (slice(offset, offset + len(values)),), values)
                    else:
                        self.copy_vlen_tiles(source, target, range(len(source)), None, lambda _: None)
                else:
                    remaining = max(1, self.budget // max(1, source.dtype.itemsize))
                    steps = []
                    for length in reversed(source.shape):
                        step = min(length, remaining)
                        steps.append(step)
                        remaining //= step
                    steps.reverse()
                    for starts in product(*(range(0, length, step) for length, step in zip(source.shape, steps))):
                        tile = tuple(slice(start, start + step) for start, step in zip(starts, steps))
                        target[tile] = self.read(source, tile)
        seen[address] = target
        self.copy_object_attrs(source, target)

    def bind_frame_dictionaries(self, source, target, seen):
        """Bind dataframe 0.1 code arrays to dictionaries in the destination file."""
        import h5py
        extra = None
        for key in (source.attrs['_index'], *source.attrs['column-order']):
            codes = source[key]
            if not isinstance(codes, h5py.Dataset) or 'categories' not in codes.attrs:
                continue
            dest_codes = target[key]
            if dest_codes.file.id != target.file.id:
                raise ValueError('unsupported_export_encoding')
            dictionary = codes.parent[codes.attrs['categories']]
            # The object address is file-local.
            local = dictionary.file.id == source.file.id
            dest = seen.get(h5py.h5o.get_info(dictionary.id).addr) if local else None
            if dest is None:
                if extra is None:
                    name = '_causalmed_categories'
                    while name in target:
                        name += '_'
                    extra = target.create_group(name)
                self.copy_object(dictionary, extra, key, seen if local else {})
                dest = extra[key]
            dest_codes.attrs['categories'] = dest.ref

    def copy_object_children(self, source, target, seen, numeric_metadata, deferred_datasets=None):
        import h5py

        for key in source:
            link = source.get(key, getlink=True)
            if isinstance(link, h5py.HardLink):
                self.copy_object(source[key], target, key, seen, numeric_metadata=numeric_metadata,
                                 deferred_datasets=deferred_datasets)
            else:
                target[key] = link

    def copy_vlen_tiles(self, source, target, rows, columns, tick):
        """Tile all axes so even one wide row can fit the string read budget."""
        from itertools import product

        remaining = min(VLEN_BLOCK_ROWS, max(1, self.budget // source.dtype.itemsize))
        steps = []
        for length in reversed(target.shape):
            step = max(1, min(length, remaining))
            steps.append(step)
            remaining //= step
        steps.reverse()

        def write_tile(bounds):
            axes = [slice(start, stop) for start, stop in bounds]
            keys = [axes[0] if isinstance(rows, range) else rows[axes[0]], *axes[1:]]
            if columns is not None:
                keys[1] = columns[axes[1]]
            try:
                block = self.read(source, tuple(keys))
            except ValueError as error:
                if str(error) != 'vlen_budget_exceeded':
                    raise
                axis = max(range(len(bounds)), key=lambda i: bounds[i][1] - bounds[i][0])
                start, stop = bounds[axis]
                if stop - start <= 1:
                    raise
                middle = (start + stop) // 2
                for limit in ((start, middle), (middle, stop)):
                    write_tile(bounds[:axis] + [limit] + bounds[axis + 1:])
            else:
                self.write_block(target, axes, block)

        if not all(target.shape):
            return
        trailing = [range(0, length, step) for length, step in zip(target.shape[1:], steps[1:])]
        for row in range(0, len(rows), steps[0]):
            for offsets in product(*trailing):
                bounds = [(start, min(start + step, length))
                          for start, step, length in zip((row, *offsets), steps, target.shape)]
                write_tile(bounds)
            tick(min(row + steps[0], len(rows)) / len(rows))

    @staticmethod
    def array_filters(dtype, shape, numeric_metadata):
        if not all(shape):
            return {}
        if numeric_metadata and dtype.kind in 'biufc':
            return dict(compression='gzip', compression_opts=2, shuffle=True)
        return dict(compression='gzip')

    def copy(self, source, parent, name, rows, columns=None, tick=lambda value: None, *, numeric_metadata=False, category_count=None):
        import h5py
        import numpy as np
        if isinstance(source, h5py.Dataset):
            if not source.shape or source.shape[0] == 0:
                self.copy_object(source, parent, name)
                return
            if columns is not None and source.ndim != 2:
                raise ValueError('unsupported_export_encoding')
            shape = (len(rows), *source.shape[1:])
            if columns is not None:
                shape = (len(rows), len(columns))
            target = parent.create_dataset(name, shape=shape, dtype=source.dtype,
                                           **self.array_filters(source.dtype, shape, numeric_metadata))
            self.attrs(source, target)
            row_bytes = math.prod(source.shape[1:]) * source.dtype.itemsize
            if (category_count is not None or
                    (numeric_metadata and source.dtype.kind in 'biufc' and columns is None
                     and 0 < row_bytes <= self.budget)):
                self.copy_numeric_rows(source, target, rows, row_bytes, tick=tick, category_count=category_count)
            elif source.ndim == 1:
                step = string_block_rows(source.dtype, max(1, self.budget // max(16, source.dtype.itemsize)))
                def read_rows(start, stop):
                    selected = rows[start:stop]
                    first, last = int(selected[0]), int(selected[-1])
                    # Use a hyperslab for contiguous strings without loading
                    # any excluded VLEN payloads across gaps.
                    selection = slice(first, last + 1) if last - first + 1 == len(selected) else selected
                    return self.read(source, selection)

                for start in range(0, len(rows), step):
                    stop = min(start + step, len(rows))
                    for offset, block in split_vlen_batch(start, stop, read_rows):
                        self.write_block(target, (slice(offset, offset + len(block)),), block)
                    tick(stop / max(1, len(rows)))
            elif is_budgeted_vlen(source.dtype):
                self.copy_vlen_tiles(source, target, rows, columns, tick)
            elif source.ndim == 2:
                # Tile wide matrices too: even a single very wide row is bounded.
                width = max(1, min(source.shape[1], self.budget // max(1, source.dtype.itemsize)))
                height = max(1, self.budget // (width * max(1, source.dtype.itemsize)))
                for start in range(0, len(rows), height):
                    rr = rows[start:start + height]
                    for left in range(0, source.shape[1], width):
                        right = min(source.shape[1], left + width)
                        if columns is None:
                            cc, dst = None, slice(left, right)
                        else:
                            lo, hi = np.searchsorted(columns, [left, right])
                            if lo == hi:
                                continue
                            cc, dst = columns[lo:hi] - left, slice(lo, hi)
                        block = self.read(source, (rr, slice(left, right)))
                        target[start:start + len(rr), dst] = block if cc is None else block[:, cc]
                    tick((start + len(rr)) / max(1, len(rows)))
            else:
                # Higher dimensional embeddings use row blocks only when a row fits.
                row_bytes = math.prod(source.shape[1:]) * max(1, source.dtype.itemsize)
                if row_bytes > self.budget:
                    raise ValueError('unsupported_export_encoding')
                step = max(1, self.budget // max(1, row_bytes))
                for start in range(0, len(rows), step):
                    target[start:start + step] = self.read(source, rows[start:start + step])
                    tick(min(1, (start + step) / max(1, len(rows))))
            return
        encoding = source.attrs.get('encoding-type', '')
        if encoding in ('csr_matrix', 'csc_matrix') or 'h5sparse_format' in source.attrs:
            self.sparse(source, parent, name, rows, columns, tick)
            return
        if encoding not in ('dataframe', 'categorical', 'nullable-integer', 'nullable-boolean', 'nullable-string-array') or columns is not None:
            raise ValueError('unsupported_export_encoding')
        count = validated_text = validate_and_write = None
        if encoding == 'categorical':
            # The former DataFrame round trip rejected invalid category codes.
            # Preserve that validation without decoding a full column/table.
            codes, categories = source['codes'], source['categories']
            if codes.ndim != 1 or codes.dtype.kind not in 'iu':
                raise ValueError('unsupported_export_encoding')
            import pandas as pd
            from anndata.io import read_elem
            try:
                dictionary = projected_category_dictionary(categories)
                if dictionary is None:
                    count = len(pd.CategoricalDtype(read_elem(categories)).categories)
                else:
                    count = len(dictionary)
                    if (isinstance(categories, h5py.Dataset) and dictionary.text
                            and is_budgeted_vlen(categories.dtype) and 0 < count <= VLEN_BLOCK_ROWS):
                        try:
                            validated_text = read_bounded_vlen(
                                categories, slice(None), decode=False,
                                byte_limit=min(self.budget // 4, 64 * 1024, vlen_byte_limit()),
                            )
                        except ValueError as error:
                            if str(error) != 'vlen_budget_exceeded':
                                raise
                        if validated_text is not None:
                            encoding_name = h5py.check_string_dtype(categories.dtype).encoding
                            for label in validated_text:
                                label.decode(encoding_name)
                            if len(set(validated_text)) != count:
                                raise ValueError('invalid_h5ad')
                    if validated_text is None:
                        validate_and_write = self.category_writer(dictionary, numeric_metadata)
                        if validate_and_write is None:
                            dictionary.validate()
            except (ValueError, TypeError) as error:
                if str(error) == 'vlen_budget_exceeded':
                    raise
                raise ValueError('unsupported_export_encoding') from None
        target = parent.create_group(name)
        self.attrs(source, target)
        if encoding == 'dataframe' and source.attrs.get('encoding-version') == '0.1.0':
            fields = {source.attrs['_index'], *source.attrs['column-order']}
            dictionaries = {}
            for key in source:
                if key in fields:
                    self.copy(source[key], target, key, rows, tick=tick, numeric_metadata=numeric_metadata)
                else:
                    self.copy_object(source[key], target, key, dictionaries)
            self.bind_frame_dictionaries(source, target, dictionaries)
            return
        for key in source:
            if encoding == 'categorical' and key == 'categories':
                self.copy_object(source[key], target, key, numeric_metadata=numeric_metadata,
                                 validated_text=validated_text, validate_and_write=validate_and_write)
            else:
                self.copy(source[key], target, key, rows, tick=tick, numeric_metadata=numeric_metadata,
                          category_count=count if key == 'codes' else None)

    def category_writer(self, dictionary, numeric_metadata):
        """Return a bounded single-pass writer for ordinary category layouts."""
        import h5py

        source = dictionary.node
        values, mask = dictionary.values, dictionary.mask
        vlen_text = dictionary.text and is_budgeted_vlen(dictionary.dtype)
        if not len(dictionary):
            return None
        mask_kinds = 'b'
        if dictionary.text:
            mask_kinds = 'biu' if vlen_text else 'biuf'
        if mask is not None and (
                not isinstance(mask, h5py.Dataset) or mask.dtype.kind not in mask_kinds
                or not isinstance(values, h5py.Dataset) or values.id == mask.id):
            return None

        def validate_and_write(destination, seen):
            try:
                target_mask = validation_key = None
                completed_copies = []
                if mask is None:
                    target_values = destination
                else:
                    # Defer by object address so an earlier alias creates the
                    # same dataset shell and keeps the original link ordering.
                    source_file = source.file.id
                    local_addresses = {
                        key: h5py.h5o.get_info(node.id).addr
                        for key, node in (('values', values), ('mask', mask))
                        if node.file.id == source_file
                    }
                    deferred = dict.fromkeys(local_addresses.values(), lambda *_: None)
                    self.copy_object_children(source, destination, seen, numeric_metadata, deferred)
                    # Soft or external links are copied as links. Only write
                    # payloads for objects owned by this copied graph.
                    target_values = seen.get(local_addresses.get('values'))
                    target_mask = seen.get(local_addresses.get('mask'))
                    file_number = h5py.h5o.get_info(source.id).fileno
                    if target_values is None and target_mask is None and len(local_addresses) == 2:
                        validation_key = (file_number, local_addresses['values'],
                                          local_addresses['mask'], dictionary.encoding)
                    values_key = file_number, local_addresses.get('values')
                    mask_key = file_number, local_addresses.get('mask')
                    # The regular metadata copy already created shells for
                    # eligible targets that belong outside this dictionary.
                    if target_values is None and values_key in self.pending_linked_copies:
                        target_values = destination.file[self.pending_linked_copies[values_key]]
                        completed_copies.append(values_key)
                    if target_mask is None and mask_key in self.pending_linked_copies:
                        target_mask = destination.file[self.pending_linked_copies[mask_key]]
                        completed_copies.append(mask_key)
                    if not completed_copies and validation_key in self.validated_linked_categories:
                        return

                if vlen_text:
                    self.write_vlen_dictionary(dictionary, target_values, destination.file)
                else:
                    def write_fixed(start, block):
                        if target_values is not None:
                            target_values[start:start + len(block)] = block

                    write_mask = None
                    if target_mask is not None and mask.dtype.kind == 'f':
                        # Both signs of zero are valid. Keep their stored bits.
                        def write_mask(start, block):
                            target_mask[start:start + len(block)] = block

                    itemsize = dictionary.dtype.itemsize
                    row_bytes = 6 * itemsize + 64 if dictionary.text else 3 * itemsize + 4
                    if mask is not None:
                        row_bytes += mask.dtype.itemsize
                    block_rows = max(1, min(8192, self.budget // row_bytes))
                    dictionary.validate_fixed_blocks(block_rows, write_fixed, write_mask=write_mask)
                for key in completed_copies:
                    del self.pending_linked_copies[key]
                if validation_key is not None and len(self.validated_linked_categories) < 1024:
                    self.validated_linked_categories.add(validation_key)
            except (ValueError, TypeError) as error:
                if str(error) in ('vlen_budget_exceeded', 'invalid_export'):
                    raise
                raise ValueError('unsupported_export_encoding') from None

        return validate_and_write

    def write_vlen_dictionary(self, dictionary, target, output_file):
        # Validation may emit tiny blocks after seeing a long label. Batch
        # native writes by payload bytes without copying the borrowed strings.
        byte_limit = min(1024 * 1024, self.budget // 4, vlen_byte_limit())
        pending = []
        pending_bytes = start_row = 0

        def flush():
            nonlocal pending_bytes
            if pending:
                write_borrowed_strings(target, start_row, pending)
                pending.clear()
                pending_bytes = 0

        def accept(start, labels):
            nonlocal pending_bytes, start_row
            size = sum(len(label) + 1 for label in labels)
            if size >= byte_limit:
                flush()
                write_borrowed_strings(target, start, labels)
                return
            if pending_bytes + size > byte_limit or len(pending) + len(labels) > VLEN_BLOCK_ROWS:
                flush()
            if not pending:
                start_row = start
            pending.extend(labels)
            pending_bytes += size

        def transfer():
            dictionary._validate_vlen_labels(accept if target is not None else None, adaptive=target is not None)
            flush()

        files = (dictionary.values.file, output_file) if target is not None else (dictionary.values.file,)
        with_small_metadata_caches(files, transfer)

    def generated_column(self, values, parent, name, rows):
        """Write selected QC values without a complete retained-column copy."""
        import h5py
        import numpy as np
        if not isinstance(values, DonorExportColumn):
            values = np.asarray(values)
        if values.ndim != 1 or values.dtype.kind not in 'biufU':
            raise ValueError('invalid_export')
        row_bytes = max(1, values.dtype.itemsize)
        if row_bytes > self.budget:
            raise ValueError('unsupported_export_encoding')
        text = values.dtype.kind == 'U'
        target = parent.create_dataset(name, (len(rows),), dtype=h5py.string_dtype('utf-8') if text else values.dtype,
                                       compression='gzip' if len(rows) else None)
        target.attrs['encoding-type'] = 'string-array' if text else 'array'
        target.attrs['encoding-version'] = '0.2.0'
        step = max(1, min(8192, self.budget // max(16, row_bytes)))
        for start in range(0, len(rows), step):
            selected = values[rows[start:start + step]]
            self.max_generated_bytes = max(self.max_generated_bytes, selected.nbytes)
            self.generated_blocks += 1
            target[start:start + len(selected)] = selected.astype(object) if text else selected

    def copy_numeric_rows(self, source, target, rows, row_bytes, *, record_bytes=0, tick=lambda _: None, category_count=None):
        """Read bounded contiguous spans for dense selections of fixed numeric fields."""
        import numpy as np

        # Allow for the source compound records, when present, and the gathered rows.
        step = max(1, min(8192, self.budget // (record_bytes + 2 * row_bytes + 8)))
        batch = max(1, step // 2)
        for start in range(0, len(rows), batch):
            selected = rows[start:start + batch]
            first, last = int(selected[0]), int(selected[-1])
            span = last - first + 1
            if span == len(selected):
                values = self.read(source, slice(first, last + 1))
            elif span <= step and span <= 2 * len(selected):
                values = self.read(source, slice(first, last + 1))[selected - first]
            else:
                values = self.read(source, selected)
            if category_count is not None and (np.any(values < -1) or np.any(values >= category_count)):
                raise ValueError('unsupported_export_encoding')
            target[start:start + len(selected)] = values
            tick((start + len(selected)) / len(rows))

    def legacy_frame(self, frame, parent, name, rows):
        """Convert one projected legacy field at a time to modern H5AD."""
        import h5py
        from anndata.io import write_elem

        group = parent.create_group(name)
        group.attrs['encoding-type'] = 'dataframe'
        group.attrs['encoding-version'] = '0.2.0'
        group.attrs['_index'] = frame.index_key
        group.attrs['column-order'] = list(frame.columns)
        for key in (frame.index_key, *frame.columns):
            dtype = frame.dtype(key)
            category = frame.categories.get(key)
            output = group
            field = key
            text = h5py.check_string_dtype(dtype) is not None
            if category is not None:
                output = group.create_group(key)
                output.attrs['encoding-type'] = 'categorical'
                output.attrs['encoding-version'] = '0.2.0'
                if isinstance(category, CategoryDictionary):
                    output.attrs['ordered'] = False
                    if category.mask is not None:
                        self.copy_object(category.node, output, 'categories')
                    else:
                        labels = output.create_dataset(
                            'categories', (len(category),),
                            dtype=h5py.string_dtype('utf-8') if category.text else category.dtype,
                        )
                        labels.attrs['encoding-type'] = 'string-array' if category.text else 'array'
                        labels.attrs['encoding-version'] = '0.2.0'
                        for start, block in category.blocks():
                            labels[start:start + len(block)] = block
                else:
                    output.attrs['ordered'] = category.ordered
                    write_elem(output, 'categories', category.categories.to_numpy())
                field = 'codes'
            numeric = dtype.kind in 'biufc'
            filters = (dict(compression='gzip', compression_opts=2, shuffle=True)
                       if numeric else dict(compression='gzip'))
            target = output.create_dataset(field, (len(rows),),
                                           dtype=h5py.string_dtype('utf-8') if text else dtype,
                                           **(filters if len(rows) else {}))
            target.attrs['encoding-type'] = 'string-array' if text else 'array'
            target.attrs['encoding-version'] = '0.2.0'
            if numeric:
                self.copy_numeric_rows(frame.dataset.fields(key), target, rows, dtype.itemsize,
                                       record_bytes=frame.dataset.dtype.itemsize)
                continue
            step = string_block_rows(dtype, max(1, min(8192, self.budget // max(1, dtype.itemsize))))
            def read_rows(start, stop):
                selected = rows[start:stop]
                first, last = int(selected[0]), int(selected[-1])
                # Dense selections avoid HDF5 point selection overhead.
                selection = slice(first, last + 1) if last - first + 1 == len(selected) else selected
                return frame.read(key, selection)

            for start in range(0, len(rows), step):
                stop = min(start + step, len(rows))
                for offset, values in split_vlen_batch(start, stop, read_rows):
                    target[offset:offset + len(values)] = values.astype(object) if text else values

    def legacy_mapping(self, source, parent, name, rows):
        group = parent.create_group(name)
        group.attrs['encoding-type'] = 'dict'; group.attrs['encoding-version'] = '0.1.0'
        if not source.dtype.names:
            if not source.size or (source.ndim > 1 and source.shape[1] == 0): return
            raise ValueError('unsupported_export_encoding')
        for key in source.dtype.names:
            dtype, dims = source.dtype[key].subdtype or (source.dtype[key], ())
            row_bytes = math.prod(dims) * dtype.itemsize
            if row_bytes > self.budget: raise ValueError('unsupported_export_encoding')
            numeric = dtype.kind in 'biufc'
            filters = (dict(compression='gzip', compression_opts=2, shuffle=True)
                       if numeric else dict(compression='gzip'))
            out = group.create_dataset(key, (len(rows), *dims), dtype=dtype, **filters)
            out.attrs['encoding-type'] = 'array'; out.attrs['encoding-version'] = '0.2.0'
            if numeric:
                self.copy_numeric_rows(source.fields(key), out, rows, row_bytes, record_bytes=source.dtype.itemsize)
            else:
                step = max(1, self.budget // max(1, row_bytes))
                for start in range(0, len(rows), step):
                    out[start:start+step] = self.read(source.fields(key), rows[start:start+step])

    @staticmethod
    def excluded_sparse_indices(minor, length, block_rows):
        """Build the smaller complement of a sorted, unique retained axis."""
        import numpy as np

        excluded = np.empty(length - len(minor), dtype=minor.dtype)
        previous, written = -1, 0
        for start in range(0, len(minor), block_rows):
            block = minor[start:start + block_rows]
            first = int(block[0])
            gaps = np.flatnonzero(np.diff(block) > 1)
            if first > previous + 1:
                gap = first - previous - 1
                excluded[written:written + gap] = np.arange(previous + 1, first, dtype=minor.dtype)
                written += gap
            for position in gaps:
                left, right = int(block[position]) + 1, int(block[position + 1])
                gap = right - left
                excluded[written:written + gap] = np.arange(left, right, dtype=minor.dtype)
                written += gap
            previous = int(block[-1])
        excluded[written:] = np.arange(previous + 1, length, dtype=minor.dtype)
        return excluded

    @staticmethod
    def sparse_hash_slots(indices, table_size):
        """Mix high index bits before reducing them to a bounded table."""
        shift = table_size.bit_length() - 1
        slots = indices.astype('int64', copy=True)
        slots ^= slots >> shift
        slots &= table_size - 1
        return slots

    def sparse_hash_index(self, minor, axis_length):
        """Store an exact rank for singleton slots and mark shared slots."""
        import numpy as np

        # Keep the packed rank path for axes it can fully cover.
        bitmap_bytes = (axis_length + 7) // 8
        bitmap_limit = min(256 * 1024, self.budget // 16)
        if bitmap_limit < 1 or bitmap_bytes <= 1 << (bitmap_limit.bit_length() - 1):
            return None
        size = 1 << (4 * len(minor) - 1).bit_length()
        dtype = np.int16 if len(minor) <= np.iinfo(np.int16).max else np.int32
        if size * np.dtype(dtype).itemsize > bitmap_limit:
            return None
        # Nonnegative entries are ranks, -1 is empty, and a shared slot
        # uses the sign bit plus eight fingerprint bits.
        collision_marker = np.iinfo(dtype).min
        table = np.full(size, -1, dtype=dtype)
        block_rows = max(1, min(8192, self.budget // 128))
        for start in range(0, len(minor), block_rows):
            block = minor[start:start + block_rows]
            slots = self.sparse_hash_slots(block, size)
            table[slots] = np.arange(start, start + len(block), dtype=dtype)
        for start in range(0, len(minor), block_rows):
            block = minor[start:start + block_rows]
            slots = self.sparse_hash_slots(block, size)
            ranks = np.arange(start, start + len(block), dtype=dtype)
            table[slots[table[slots] != ranks]] = collision_marker
        shift = size.bit_length() - 1
        for start in range(0, len(minor), block_rows):
            block = minor[start:start + block_rows]
            slots = self.sparse_hash_slots(block, size)
            shared = table[slots] < -1
            fingerprints = (1 << ((block[shared] >> shift) & 7)).astype(dtype)
            np.bitwise_or.at(table, slots[shared], fingerprints)
        return table

    @staticmethod
    def sparse_membership_filter(minor, axis_length, budget):
        """Skip misses before binary search using a bounded packed filter."""
        import numpy as np

        capacity = min(256 * 1024, budget // 16)
        if capacity < 1 or len(minor) > axis_length // 4:
            return None
        # Power-of-two wrapping keeps the filter useful for larger axes too.
        axis_bytes = (axis_length + 7) // 8
        size = min(1 << (axis_bytes - 1).bit_length(), 1 << (capacity.bit_length() - 1))
        if size < axis_bytes and len(minor) > size:
            return None
        bitmap = np.zeros(size, dtype=np.uint8)
        bit_masks = np.array([1 << bit for bit in range(8)], dtype=np.uint8)
        wrap = size * 8 - 1
        block_rows = max(1, min(8192, budget // 128))
        for start in range(0, len(minor), block_rows):
            positions = minor[start:start + block_rows].astype(np.int64, copy=False) & wrap
            np.bitwise_or.at(bitmap, positions >> 3, bit_masks[positions & 7])
        ranks = offsets = None
        if size == (1 << (axis_bytes - 1).bit_length()) and size * 6 + 8192 <= budget // 8:
            bits = np.unpackbits(np.arange(256, dtype=np.uint8)[:, None], axis=1, bitorder='little')
            counts = bits.sum(axis=1, dtype=np.uint8)
            ranks = np.where(bits, bits.cumsum(axis=1, dtype=np.int8) - 1, -1).astype(np.int8)
            offsets = np.empty(size, dtype=np.int32)
            offsets[0] = 0
            np.cumsum(counts[bitmap[:-1]], dtype=np.int32, out=offsets[1:])
        return bitmap, bit_masks, wrap, ranks, offsets

    def sparse(self, source, parent, name, rows, columns, tick):
        import h5py
        import numpy as np
        csr = source.attrs.get('encoding-type', '') == 'csr_matrix' or source.attrs.get('h5sparse_format', '') == 'csr'
        source_shape = tuple(source.attrs.get('shape', source.attrs.get('h5sparse_shape')))
        major = rows if csr else (range(source_shape[1]) if columns is None else columns)
        minor = columns if csr else rows
        target = parent.create_group(name)
        self.attrs(source, target)
        target.attrs['shape'] = (len(rows), source_shape[1] if columns is None else len(columns))
        target.attrs['encoding-type'] = 'csr_matrix' if csr else 'csc_matrix'
        target.attrs['encoding-version'] = '0.1.0'
        for key in ('h5sparse_shape', 'h5sparse_format'):
            if key in target.attrs: del target.attrs[key]
        # Sparse inputs are scanned in order. Retain nearby decoded chunks
        # without letting each HDF5 dataset build a multi-megabyte cache.
        def open_input(key):
            dataset = source[key]
            if dataset.chunks is None:
                return dataset
            chunk_bytes = dataset.chunks[0] * dataset.dtype.itemsize
            access = dataset.id.get_access_plist()
            slots, default_bytes, weight = access.get_chunk_cache()
            cache_bytes = min(default_bytes, max(256 * 1024, 2 * chunk_bytes))
            if cache_bytes == default_bytes:
                return dataset
            dataset.id.close()
            access.set_chunk_cache(min(slots, 127), cache_bytes, weight)
            return h5py.Dataset(h5py.h5d.open(source.id, key.encode('ascii'), dapl=access))

        source_values = open_input('data')
        source_indices = open_input('indices')
        source_pointers = open_input('indptr')
        # Match each compressed chunk to one full output buffer. This keeps
        # the chunk index compact and avoids revisiting partially written chunks.
        entry_bytes = source_values.dtype.itemsize + source_indices.dtype.itemsize
        capacity = max(1, min(self.budget // 4, 256 * 1024) // entry_bytes)
        output_options = dict(chunks=(capacity,), shuffle=True, compression='gzip', compression_opts=2,
                              rdcc_nbytes=256 * 1024, rdcc_nslots=127)
        values = target.create_dataset('data', (0,), maxshape=(None,), dtype=source_values.dtype,
                                       **output_options)
        indices = target.create_dataset('indices', (0,), maxshape=(None,), dtype=source_indices.dtype,
                                        **output_options)
        pointers = target.create_dataset('indptr', (len(major)+1,), dtype=source_pointers.dtype)
        pointers[0] = 0
        # Batch small writes to avoid resizing and touching compressed chunks
        # for each sparse segment. Reserve the buffer space within the block budget.
        value_buffer = np.empty(capacity, dtype=values.dtype)
        index_buffer = np.empty(capacity, dtype=indices.dtype)
        # Read ahead in bounded contiguous windows. The extra reservation
        # covers the prior window while its replacement is being read.
        pointer_width = source_pointers.dtype.itemsize
        pointer_count = max(2, min(4096, self.budget // 16) // pointer_width)
        read_count = max(1, min(128 * 1024, self.budget // 8) // entry_bytes)
        # Write sparse offsets as slices instead of one HDF5 write per segment.
        output_pointers = np.empty(pointer_count, dtype=pointers.dtype)
        reserved = (capacity * entry_bytes + output_pointers.nbytes
                    + 2 * (pointer_count * pointer_width + read_count * entry_bytes))
        inverse = excluded = membership = hashed = None
        minor_length = int(source_shape[1 if csr else 0])
        if (minor is not None and len(minor) and minor.dtype.kind == 'i'
                and 0 <= minor[0] <= minor[-1] < minor_length):
            inverse_bytes = minor_length * minor.dtype.itemsize
            if 2 * inverse_bytes <= min(512 * 1024, self.budget // 8):
                # Small axes fit a direct row lookup. Leave large axes on the
                # disk-backed search path and reserve space for construction.
                inverse = np.full(minor_length, -1, dtype=minor.dtype)
                inverse[minor] = np.arange(len(minor), dtype=minor.dtype)
                reserved += inverse.nbytes
            else:
                excluded_count = minor_length - len(minor)
                if (0 <= excluded_count <= minor_length // 16
                        and minor_length - 1 <= np.iinfo(minor.dtype).max
                        and 2 * excluded_count * minor.dtype.itemsize <= min(256 * 1024, self.budget // 16)):
                    if excluded_count:
                        excluded = self.excluded_sparse_indices(
                            minor, minor_length, max(1, min(8192, self.budget // 128)),
                        )
                    else:
                        excluded = np.empty(0, dtype=minor.dtype)
                    reserved += excluded.nbytes
                elif len(minor) <= minor_length // 4:
                    hashed = self.sparse_hash_index(minor, minor_length)
                    if hashed is not None:
                        reserved += hashed.nbytes
                    else:
                        membership = self.sparse_membership_filter(minor, minor_length, self.budget)
                        if membership is not None:
                            reserved += sum(array.nbytes for array in membership if isinstance(array, np.ndarray))
        step = max(1, (self.budget - reserved) // (entry_bytes + 32))
        pointer_base = data_base = 0
        pointer_block = value_block = index_block = ()
        buffered = 0
        written = 0

        def append(vv, ii):
            nonlocal written
            end = written + len(vv)
            values.resize((end,))
            indices.resize((end,))
            values[written:end] = vv
            indices[written:end] = ii
            written = end

        for out_index, original in enumerate(major):
            original = int(original)
            if not pointer_base <= original < pointer_base + len(pointer_block) - 1:
                pointer_base = original
                pointer_block = self.read(source_pointers, slice(original, original + pointer_count))
            offset = original - pointer_base
            left, right = map(int, pointer_block[offset:offset + 2])
            for start in range(left, right, step):
                stop = min(right, start + step)
                if data_base <= start and stop <= data_base + len(value_block):
                    selection = slice(start - data_base, stop - data_base)
                    ii, vv = index_block[selection], value_block[selection]
                elif stop - start < read_count:
                    data_base = start
                    selection = slice(start, min(len(source_values), start + read_count))
                    index_block = self.read(source_indices, selection)
                    value_block = self.read(source_values, selection)
                    ii, vv = index_block[:stop - start], value_block[:stop - start]
                else:
                    ii = self.read(source_indices, slice(start, stop))
                    vv = self.read(source_values, slice(start, stop))
                if inverse is not None:
                    in_range = (ii >= 0) & (ii < minor_length)
                    positions = inverse[np.where(in_range, ii, 0)]
                    keep = in_range & (positions >= 0)
                    ii, vv = positions[keep].astype(indices.dtype), vv[keep]
                elif excluded is not None:
                    in_range = (ii >= 0) & (ii < minor_length)
                    query = np.where(in_range, ii, 0).astype(minor.dtype, copy=False)
                    if len(excluded):
                        removed = np.searchsorted(excluded, query)
                        in_range &= excluded[np.minimum(removed, len(excluded) - 1)] != query
                        query = query - removed
                    ii, vv = query[in_range].astype(indices.dtype), vv[in_range]
                elif hashed is not None:
                    ranks = hashed[self.sparse_hash_slots(ii, len(hashed))]
                    in_range = (ii >= 0) & (ii <= min(minor_length - 1, np.iinfo(minor.dtype).max))
                    shift = len(hashed).bit_length() - 1
                    collisions = np.flatnonzero(in_range & (ranks < -1))
                    if len(collisions):
                        fingerprints = 1 << ((ii[collisions].astype(np.int64, copy=False) >> shift) & 7)
                        collisions = collisions[(ranks[collisions] & fingerprints) != 0]
                        positions = np.searchsorted(minor, ii[collisions].astype(minor.dtype, copy=False))
                        ranks[collisions] = np.where(positions < len(minor), positions, -1)
                    candidates = in_range & (ranks >= 0)
                    positions = ranks[candidates]
                    keep = minor[positions] == ii[candidates]
                    ii, vv = positions[keep].astype(indices.dtype), vv[candidates][keep]
                elif membership is not None:
                    bitmap, bit_masks, wrap, ranks, offsets = membership
                    wrapped = ii.astype(np.int64, copy=False) & wrap
                    bit = wrapped & 7
                    wrapped >>= 3
                    buckets = wrapped
                    candidates = (ii >= 0) & (ii <= min(minor_length - 1, np.iinfo(minor.dtype).max))
                    if ranks is not None:
                        local_ranks = ranks[bitmap[buckets], bit]
                        candidates &= local_ranks >= 0
                        del bit
                        positions = offsets[buckets[candidates]] + local_ranks[candidates]
                        ii, vv = positions.astype(indices.dtype, copy=False), vv[candidates]
                    else:
                        candidates &= (bitmap[buckets] & bit_masks[bit]) != 0
                        del buckets, wrapped, bit
                        query = ii[candidates].astype(minor.dtype, copy=False)
                        positions = np.searchsorted(minor, query)
                        keep = (positions < len(minor)) & (minor[np.minimum(positions, len(minor) - 1)] == query)
                        ii, vv = positions[keep].astype(indices.dtype), vv[candidates][keep]
                elif minor is not None:
                    # Match dtypes on the small query block so NumPy does not
                    # promote and copy the entire disk-backed index.
                    in_range = (ii >= 0) & (ii <= np.iinfo(minor.dtype).max)
                    query = np.where(in_range, ii, 0).astype(minor.dtype, copy=False)
                    positions = np.searchsorted(minor, query)
                    keep = in_range & (positions < len(minor))
                    if len(minor):
                        keep &= minor[np.minimum(positions, len(minor)-1)] == ii
                    ii, vv = positions[keep].astype(indices.dtype), vv[keep]
                consumed = 0
                while consumed < len(vv):
                    count = min(capacity - buffered, len(vv) - consumed)
                    value_buffer[buffered:buffered + count] = vv[consumed:consumed + count]
                    index_buffer[buffered:buffered + count] = ii[consumed:consumed + count]
                    consumed += count
                    buffered += count
                    if buffered == capacity:
                        append(value_buffer, index_buffer)
                        buffered = 0
            pointer_slot = out_index % pointer_count
            output_pointers[pointer_slot] = written + buffered
            if pointer_slot == pointer_count - 1 or out_index + 1 == len(major):
                pointers[out_index - pointer_slot + 1:out_index + 2] = output_pointers[:pointer_slot + 1]
            if out_index % max(1, len(major)//100) == 0:
                tick((out_index+1) / max(1, len(major)))
        if buffered:
            append(value_buffer[:buffered], index_buffer[:buffered])


def retained_row_index(retained, *, count=None, memory_limit=0):
    """Build a compact index in source order, spilling above the memory limit."""
    import numpy as np

    dtype = np.int32 if len(retained) <= np.iinfo(np.int32).max + 1 else np.int64
    if count is None:
        count = int(np.count_nonzero(retained))
    rows = scratch_vector(count, dtype, memory_limit=memory_limit)
    offset = 0
    for start in range(0, len(retained), 8192):
        block = np.flatnonzero(retained[start:start + 8192]) + start
        rows[offset:offset + len(block)] = block
        offset += len(block)
    return rows


def stream_retained_h5ad(source, output, manifest, arrays, expected, progress, block_bytes=8 * 1024 * 1024):
    import h5py
    import numpy as np
    import json
    from anndata.io import read_elem, write_elem
    rows = retained_row_index(arrays['retained'])
    copier = H5adStreamCopy(block_bytes)
    provenance = 'causalmed_qc_' + manifest['analysisId'].replace('-', '')
    columns = {key: provenance + '_' + key for key in ('source_row', 'retained', 'total_counts', 'detected_genes', 'mito_percent', 'donor_id', 'donor_missing')}
    if 'canonical_donor_id' in arrays:
        columns.update({key: provenance + '_' + key for key in ('canonical_donor_id', 'canonical_donor_reviewed')})
    # The destination is written in order, including annotation datasets.
    with (
        h5py.File(source, 'r') as original,
        h5py.File(output, 'w', rdcc_nbytes=256 * 1024, rdcc_nslots=127) as result,
    ):
        legacy = isinstance(original['obs'], h5py.Dataset)
        obs_frame = read_research_frame(original['obs'])
        if isinstance(obs_frame, H5Frame) and obs_frame.reference_categories:
            check_referenced_donor_ids(obs_frame, manifest['qc']['options']['donorColumn'], arrays['donor_id'])
        if legacy:
            if not isinstance(obs_frame, LegacyFrame):
                raise ValueError('unsupported_export_encoding')
            var_original, converted_categories = configure_legacy_categories(
                obs_frame, read_research_frame(original['var']), original, exporting=True
            )
        elif not isinstance(obs_frame, H5Frame):
            raise ValueError('unsupported_export_encoding')
        shape = original['X'].shape if isinstance(original['X'], h5py.Dataset) else tuple(original['X'].attrs.get('shape', original['X'].attrs.get('h5sparse_shape')))
        if shape != (manifest['source']['cells'], manifest['source']['genes']) or not index_matches(obs_frame, arrays['cell_id']):
            raise ValueError('file_changed')
        if provenance in original.get('uns', {}) or any(key in (obs_frame.columns if legacy else original['obs']) for key in columns.values()):
            raise ValueError('metadata_collision')
        if not legacy:
            copier.plan_linked_copies(original)
        progress(10, 'writing')
        copier.attrs(original, result)
        result.attrs['encoding-type'] = 'anndata'; result.attrs['encoding-version'] = '0.1.0'
        tasks = [('X', rows, None)] if legacy else [('obs', rows, None), ('X', rows, None)]
        for mapping in ('layers', 'obsm', 'obsp'):
            if mapping in original:
                if isinstance(original[mapping], h5py.Dataset):
                    if not legacy or mapping != 'obsm': raise ValueError('unsupported_export_encoding')
                    copier.legacy_mapping(original[mapping], result, mapping, rows)
                else:
                    group = result.create_group(mapping); copier.attrs(original[mapping], group)
                    tasks.extend((f'{mapping}/{key}', rows, rows if mapping == 'obsp' else None) for key in original[mapping])
        if 'raw' in original:
            group = result.create_group('raw'); copier.attrs(original['raw'], group)
            for key in original['raw']:
                if key == 'X': tasks.append(('raw/X', rows, None))
                elif key == 'var' and isinstance(original['raw'][key], h5py.Dataset):
                    raw_var = read_research_frame(original['raw'][key])
                    copier.legacy_frame(raw_var, group, key, range(len(raw_var)))
                else: copier.copy_object(original['raw'][key], group, key, numeric_metadata=key in ('var', 'varm'))
        if 'raw.X' in original:
            if 'raw' in result or 'raw.var' not in original: raise ValueError('unsupported_export_encoding')
            group = result.create_group('raw'); group.attrs['encoding-type'] = 'raw'; group.attrs['encoding-version'] = '0.1.0'
            raw_var = read_research_frame(original['raw.var'])
            if isinstance(raw_var, LegacyFrame):
                copier.legacy_frame(raw_var, group, 'var', range(len(raw_var)))
            else:
                copier.copy_object(original['raw.var'], group, 'var')
            if 'raw.varm' in original:
                if isinstance(original['raw.varm'], h5py.Dataset): copier.legacy_mapping(original['raw.varm'], group, 'varm', np.arange(len(raw_var)))
                else: copier.copy_object(original['raw.varm'], group, 'varm')
            tasks.append(('raw.X',rows,None))
        for key in original:
            if key in ('raw.X','raw.var','raw.varm'): continue
            if legacy and key == 'varm' and isinstance(original[key], h5py.Dataset):
                copier.legacy_mapping(original[key],result,key,np.arange(len(var_original))); continue
            if key not in ('X', 'obs', 'layers', 'obsm', 'obsp', 'raw') and not (legacy and key == 'var'):
                copier.copy_object(original[key], result, key, numeric_metadata=not legacy and key in ('var', 'varm'))
        last_percent = 9
        def advance(value):
            nonlocal last_percent
            if value > last_percent:
                last_percent = value
                progress(value, 'writing')
        for number, (path, rr, cc) in enumerate(tasks):
            parent, _, name = ('raw/X' if path == 'raw.X' else path).rpartition('/')
            copier.copy(original[path], result[parent] if parent else result, name, rr, cc,
                        lambda fraction, number=number: advance(10 + int(65*(number+fraction)/len(tasks))),
                        numeric_metadata=path == 'obs' or path.startswith('obsm/'))
        copier.finish_linked_copies(original, result)
        if legacy:
            for key in converted_categories:
                del result['uns'][key]
            if isinstance(var_original, LegacyFrame):
                copier.legacy_frame(var_original, result, 'var', range(len(var_original)))
            elif isinstance(var_original, H5Frame):
                copier.copy_object(original['var'], result, 'var')
            else:
                write_elem(result, 'var', var_original)
            copier.legacy_frame(obs_frame, result, 'obs', rows)
        # Original columns are already present. Append QC columns in bounded
        # selected-row blocks for both modern and legacy input layouts.
        obs_group = result['obs']
        order = list(obs_group.attrs['column-order'])
        for key, column in columns.items():
            copier.generated_column(arrays[key], obs_group, column, rows)
            order.append(column)
        obs_group.attrs['column-order'] = order
        if 'uns' not in result: write_elem(result, 'uns', {})
        write_elem(result['uns'], provenance, {'manifest_json': json.dumps(manifest, ensure_ascii=False, allow_nan=False, sort_keys=True),
                                             'obs_columns_json': json.dumps(columns, sort_keys=True), 'selection_manifest_sha256': expected['manifestSha256']})
        if 'cohort' in manifest:
            origin = manifest['cohort']
            definition_id = json.loads(origin['definition_json'])['id']
            key = 'causalmed_cohort_' + definition_id.replace('-', '')
            if key in result['uns']:
                raise ValueError('metadata_collision')
            write_elem(result['uns'], key, origin)
    progress(80, 'export_verify')
    with h5py.File(output, 'r') as check:
        shape = check['X'].shape if isinstance(check['X'], h5py.Dataset) else tuple(check['X'].attrs['shape'])
        # Identity verification needs the row index, not every annotation column.
        obs = check['obs']
        if shape != (len(rows), manifest['source']['genes']) or not index_matches(read_research_frame(obs), arrays['cell_id'], rows):
            raise ValueError('export_verification_failed')
        if read_elem(check['uns'][provenance])['manifest_json'] != json.dumps(manifest, ensure_ascii=False, allow_nan=False, sort_keys=True):
            raise ValueError('export_verification_failed')
    return provenance, {'blockBudgetBytes': copier.budget, 'maxReadBlockBytes': copier.max_read_bytes, 'readBlocks': copier.blocks, 'maxGeneratedBlockBytes': copier.max_generated_bytes, 'generatedBlocks': copier.generated_blocks}
