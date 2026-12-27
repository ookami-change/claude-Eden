// Guest -> Mac. Only a matching copy request may create a staged file batch.
// The Guest never selects a Mac directory, path, permission or executable action.
static BOOL FileInteger(id value, NSUInteger maximum) {
    return [value isKindOfClass:NSNumber.class] &&
        CFGetTypeID((__bridge CFTypeRef)value)!=CFBooleanGetTypeID() &&
        !CFNumberIsFloatType((__bridge CFNumberRef)value) &&
        [value longLongValue]>=0 && [value unsignedLongLongValue]<=maximum;
}

static BOOL FileBasename(id name) {
    if(![name isKindOfClass:NSString.class] || ![name length] || [name hasPrefix:@"."] ||
       ![name canBeConvertedToEncoding:NSUTF8StringEncoding] ||
       [name lengthOfBytesUsingEncoding:NSUTF8StringEncoding]>255)return NO;
    NSCharacterSet *separators=[NSCharacterSet characterSetWithCharactersInString:@"/\\:"];
    return [name rangeOfCharacterFromSet:separators].location==NSNotFound &&
           [name rangeOfCharacterFromSet:NSCharacterSet.controlCharacterSet].location==NSNotFound;
}

@interface WorkspaceStagedFiles : NSObject
@property(strong) NSURL *root;
@property(copy) NSArray<NSURL*> *urls;
@property NSUInteger size;
@property NSTimeInterval expires;
@end

@implementation WorkspaceStagedFiles
- (void)dealloc {
    if(_root)[NSFileManager.defaultManager removeItemAtURL:_root error:NULL];
}
@end

@interface WorkspaceFileCopy : NSObject
@property(copy) NSString *identifier;
@property(copy) NSString *ticket;
@property NSInteger revision;
@property NSTimeInterval deadline;
@property(copy) BOOL (^sendCopyKey)(void);
@property BOOL requested;
@property BOOL complete;
@property(copy) NSArray *items;
@property(copy) NSString *digest;
@property NSUInteger size;
@property(strong) NSMutableData *data;
@end

@implementation WorkspaceFileCopy
- (BOOL)accept:(NSDictionary*)msg {
    if(self.complete || !self.requested || ![self.identifier isEqual:msg[@"copy"]] ||
       ![self.ticket isEqual:msg[@"id"]] || ![msg[@"v"] isEqual:@2] ||
       NSProcessInfo.processInfo.systemUptime>=self.deadline)return NO;
    NSString *step=msg[@"step"];
    if(self.sendCopyKey){
        if(![step isEqual:@"armed"])return NO;
        BOOL (^send)(void)=self.sendCopyKey;
        self.sendCopyKey=nil;
        return send();
    }
    if(!self.items){
        NSArray *items=msg[@"items"];
        NSString *digest=msg[@"sha256"];
        if(![step isEqual:@"begin"] || ![items isKindOfClass:NSArray.class] ||
           !items.count || items.count>200 || ![digest isKindOfClass:NSString.class] ||
           digest.length!=64)return NO;
        NSUInteger total=0;
        for(NSDictionary *item in items){
            if(![item isKindOfClass:NSDictionary.class] || item.count!=2 ||
               !FileBasename(item[@"name"]) || !FileInteger(item[@"size"],AttachmentLimit-total))return NO;
            total+=[item[@"size"]unsignedIntegerValue];
        }
        self.items=items;
        self.digest=digest;
        self.size=total;
        self.data=[NSMutableData data];
        self.deadline=NSProcessInfo.processInfo.systemUptime+30;
        return YES;
    }
    if([step isEqual:@"chunk"]){
        NSString *encoded=msg[@"data"];
        if(!FileInteger(msg[@"offset"],self.size) || [msg[@"offset"]unsignedIntegerValue]!=self.data.length ||
           ![encoded isKindOfClass:NSString.class] || encoded.length>4*((AttachmentChunk+2)/3))return NO;
        NSData *part=[[NSData alloc]initWithBase64EncodedString:encoded options:0];
        if(!part.length || part.length>AttachmentChunk || part.length>self.size-self.data.length)return NO;
        [self.data appendData:part];
        return YES;
    }
    self.complete=[step isEqual:@"end"] && self.data.length==self.size;
    return self.complete;
}

// Hash and write away from AppKit. A failed or cancelled batch is never published.
- (WorkspaceStagedFiles*)stage {
    if(!self.complete || ![AttachmentDigest(self.data)isEqual:self.digest])return nil;
    NSURL *temp=[NSURL fileURLWithPath:NSTemporaryDirectory() isDirectory:YES];
    NSURL *root=[temp URLByAppendingPathComponent:NSUUID.UUID.UUIDString isDirectory:YES];
    if(mkdir(root.fileSystemRepresentation,0700))return nil;
    WorkspaceStagedFiles *files=[WorkspaceStagedFiles new];
    files.root=root;
    NSMutableArray *urls=[NSMutableArray array];
    NSUInteger offset=0;
    for(NSDictionary *item in self.items){
        @autoreleasepool {
            // Separate subdirectories preserve duplicate basenames.
            NSURL *folder=[root URLByAppendingPathComponent:@(urls.count).stringValue isDirectory:YES];
            NSURL *url=[folder URLByAppendingPathComponent:item[@"name"] isDirectory:NO];
            if(!url || mkdir(folder.fileSystemRepresentation,0700))return nil;
            int fd=open(url.fileSystemRepresentation,O_WRONLY|O_EXCL|O_CREAT|O_NOFOLLOW|O_CLOEXEC,0600);
            if(fd<0)return nil;
            NSUInteger size=[item[@"size"]unsignedIntegerValue],remaining=size;
            while(remaining){
                ssize_t n=write(fd,(const char*)self.data.bytes+offset,remaining);
                if(n<0 && errno==EINTR)continue;
                if(n<=0)break;
                offset+=n;remaining-=n;
            }
            if(close(fd) || remaining ||
               ![url setResourceValue:@{} forKey:NSURLQuarantinePropertiesKey error:NULL])return nil;
            [urls addObject:url];
        }
    }
    files.size=self.size;
    files.urls=urls;
    files.expires=NSProcessInfo.processInfo.systemUptime+600;
    return files;
}
@end
