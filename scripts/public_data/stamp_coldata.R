# Extract the deposited SingleCellExperiment's existing columns with qs only.
args <- commandArgs(trailingOnly = TRUE)
sce <- qs::qread(args[1], strict = TRUE)
stopifnot(identical(as.character(attr(sce, "class")), "SingleCellExperiment"))
cd <- attr(sce, "colData")
fields <- attr(cd, "listData")
cluster <- "RNA_nbclust_15556049.cdbc.4d77.a26d.acf08f485c20_1_clusters"
required <- c("cell", "sample", "fov", cluster, "nCount_RNA", "nFeature_RNA")
stopifnot(all(required %in% names(fields)),
          identical(as.character(fields$cell), attr(cd, "rownames")))
out <- as.data.frame(fields[required], stringsAsFactors = FALSE)
names(out) <- c("barcode", "sample", "fov", "deposited_cluster", "nCount_RNA", "nFeature_RNA")
write.table(out, file=args[2], sep="\t", row.names=FALSE, quote=TRUE, na="")
writeLines(names(fields), args[3])
