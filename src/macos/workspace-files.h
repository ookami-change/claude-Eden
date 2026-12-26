// Optional compatibility with an already installed, trusted Guest file receiver.
// Called only for an explicit Paste when the active clipboard session allows outbound data.
- (void)openFileManager:(id)sender {
    if(self.vm.state!=VZVirtualMachineStateRunning || IntegrationsLocked())return;
    [self runGuestInputCommand:@[@"/usr/local/bin/workspace-file-receive",@"open"] completion:^(NSDictionary *reply){
        if(![reply[@"opened"]isEqual:@YES])[self inputNotice:@"无法打开虚拟机文件管理器。"];
    }];
}

- (BOOL)collectFile:(NSURL*)url name:(NSString*)name items:(NSMutableArray*)items bytes:(NSUInteger*)total {
    struct stat st;
    if(items.count>=200 || name.pathComponents.count>32 || !url.isFileURL ||
       lstat(url.fileSystemRepresentation,&st) || S_ISLNK(st.st_mode))return NO;
    if(S_ISDIR(st.st_mode)){
        NSArray *children=[NSFileManager.defaultManager contentsOfDirectoryAtURL:url
             includingPropertiesForKeys:nil options:NSDirectoryEnumerationSkipsHiddenFiles error:NULL];
        if(!children)return NO;
        for(NSURL *child in children){
            NSString *path=[name stringByAppendingPathComponent:child.lastPathComponent];
            if(![self collectFile:child name:path items:items bytes:total])return NO;
        }
        return YES;
    }
    if(!S_ISREG(st.st_mode) || st.st_size<0 || (NSUInteger)st.st_size>32*1024*1024-*total)return NO;
    *total+=(NSUInteger)st.st_size;
    [items addObject:@{@"url":url,@"name":name,@"size":@(st.st_size),@"inode":@(st.st_ino),@"device":@(st.st_dev)}];
    return YES;
}

- (NSDictionary*)fileRequest:(NSArray*)args session:(NSString*)ticket {
    if(![ticket isEqual:self.controls.session] || !ClipAllows(self.controls.activeMode,@"out"))return nil;
    NSArray *argv=[@[@"/usr/local/bin/workspace-file-receive"] arrayByAddingObjectsFromArray:args];
    // Share the serialized maintenance transport without logging paths or chunks.
    __block NSDictionary *reply=nil;
    dispatch_sync(self.maintenanceQueue,^{
        if([ticket isEqual:self.controls.session] && ClipAllows(self.controls.activeMode,@"out") && self.maintenanceV2)
            reply=[self maintExchange:@{@"argv":argv,@"timeout":@30} timeout:45];
    });
    if(![reply[@"exit_code"]isEqual:@0] || ![reply[@"stdout"]isKindOfClass:NSString.class])return nil;
    NSData *raw=[reply[@"stdout"]dataUsingEncoding:NSUTF8StringEncoding];
    id result=[NSJSONSerialization JSONObjectWithData:raw options:0 error:NULL];
    return [result isKindOfClass:NSDictionary.class]?result:nil;
}

- (BOOL)sendFile:(NSDictionary*)item session:(NSString*)ticket {
    NSURL *url=item[@"url"];
    int fd=open(url.fileSystemRepresentation,O_RDONLY|O_NOFOLLOW|O_NONBLOCK);
    if(fd<0)return NO;
    struct stat st;
    if(fstat(fd,&st) || !S_ISREG(st.st_mode) || ![item[@"inode"]isEqual:@(st.st_ino)] ||
       ![item[@"device"]isEqual:@(st.st_dev)] || ![item[@"size"]isEqual:@(st.st_size)]){
        close(fd);return NO;
    }
    NSFileHandle *file=[[NSFileHandle alloc]initWithFileDescriptor:fd closeOnDealloc:YES];
    NSData *data=[file readDataUpToLength:(NSUInteger)st.st_size+1 error:NULL];
    [file closeFile];
    if(!data || data.length!=(NSUInteger)st.st_size)return NO;
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(data.bytes,(CC_LONG)data.length,digest);
    NSMutableString *hex=[NSMutableString string];
    for(int i=0;i<CC_SHA256_DIGEST_LENGTH;i++)[hex appendFormat:@"%02x",digest[i]];
    NSDictionary *begin=[self fileRequest:@[@"begin",item[@"name"],[item[@"size"]stringValue],hex] session:ticket];
    NSString *identifier=begin[@"id"];
    if(![begin[@"begun"]isEqual:@YES] || ![identifier isKindOfClass:NSString.class] || identifier.length>128)return NO;
    for(NSUInteger pos=0;pos<data.length;pos+=60*1024){
        @autoreleasepool {
            NSData *block=[data subdataWithRange:NSMakeRange(pos,MIN(60*1024,data.length-pos))];
            NSDictionary *ack=[self fileRequest:@[@"chunk",identifier,[block base64EncodedStringWithOptions:0]] session:ticket];
            if(![ack[@"chunk"]isEqual:@YES])return NO;
        }
    }
    return [[self fileRequest:@[@"commit",identifier] session:ticket][@"saved"]isEqual:@YES];
}

- (BOOL)pasteSelectedFiles {
    NSPasteboard *board=NSPasteboard.generalPasteboard;
    NSArray *urls=[board readObjectsForClasses:@[NSURL.class] options:@{NSPasteboardURLReadingFileURLsOnlyKey:@YES}];
    if(!urls.count)return NO;
    if([board.types containsObject:@"org.nspasteboard.ConcealedType"] ||
       [board.types containsObject:@"org.nspasteboard.TransientType"])return YES;
    NSString *ticket=self.controls.session;
    NSMutableArray *items=[NSMutableArray array];NSUInteger total=0;
    for(NSURL *url in urls){
        if(![self collectFile:url name:url.lastPathComponent items:items bytes:&total]){
            [self inputNotice:@"只支持普通文件，每批最多 200 个、共 32 MiB。"];return YES;
        }
    }
    if(!items.count)return YES;
    NSAlert *alert=[NSAlert new];alert.messageText=@"将文件复制到虚拟机？";
    alert.informativeText=[NSString stringWithFormat:@"共 %lu 个文件。文件内容不进行凭据检测。",(unsigned long)items.count];
    [alert addButtonWithTitle:@"取消"];[alert addButtonWithTitle:@"复制"];
    [alert beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse response){
        if(response!=NSAlertSecondButtonReturn)return;
        dispatch_async(self.inputQueue,^{
            BOOL ok=YES;
            for(NSDictionary *item in items){
                @autoreleasepool {
                    if(![ticket isEqual:self.controls.session] || !ClipAllows(self.controls.activeMode,@"out") ||
                       ![self sendFile:item session:ticket]){ok=NO;break;}
                }
            }
            AuditEvent(@"send",ok?@"ok":@"failed",ok?@"none":@"unavailable");
            dispatch_async(dispatch_get_main_queue(),^{
                [self inputNotice:ok?@"文件已复制到虚拟机 Workspace。":@"传输中断，请检查虚拟机中已保存的文件。"];
            });
        });
    }];
    return YES;
}
